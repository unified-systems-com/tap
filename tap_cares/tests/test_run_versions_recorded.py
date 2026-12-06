"""Versions carried before the adapter existed are recorded (Issue# 1717 - tap).

``collection_job`` 4 and 5 and ``emission_job`` 2 shipped in v0.6.4 with their rows converted by
``tap_cares`` migrations 0003 and 0005 and their versions never recorded. A grid created before
that release kept a catalog behind its rows, and the migration to ``collection_job`` 6 aborted on
it. Migration 0010 records the three versions through the adapter's ``carried_by`` form
(req-grid-entity-model-version rule 34), and 0011 then carries the type to 6.

The rows here are what such a grid holds: version 5 values under a catalog that says 3. Such a
grid has kept running since, so it also holds jobs written after the upgrade, whose FLIP entries
already mean what the fields mean now. The repair moves an entry only when every write its batch
made to the row is recorded before the carrying migration was applied (rule 34). The batches and
their events here are real ones, dated on either side of that moment; a batch's own age is varied
separately, because a run's lifecycle batch is opened once and written through for the whole run.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from importlib import import_module
from typing import Any, cast

import pytest
from django.db import connection, transaction
from django.db.migrations.loader import MigrationLoader
from django.db.migrations.recorder import MigrationRecorder

from tap_cares.models import CollectionJob
from tap_grid import model_version, version_migration
from tap_grid.models import BatchEvent, Entity
from tap_grid.write_guard import below_pipeline_write

RECORDED = import_module("tap_cares.migrations.0010_run_versions_recorded")
VERSION_6 = import_module("tap_cares.migrations.0011_collection_job_version_6")

pytestmark = pytest.mark.django_db


def _upgraded_at() -> Any:
    """When the earliest of the carrying migrations (0003, 0005) was applied on this database."""
    applied = (
        MigrationRecorder(connection)
        .migration_qs.filter(app="tap_cares", name__in=[name.partition(".")[2] for _, _, name in RECORDED._CARRIED])
        .order_by("applied")
        .values_list("applied", flat=True)
        .first()
    )
    assert applied is not None
    return applied


def _batch(label: str, *, before_the_upgrade: bool) -> str:
    """A batch a FLIP entry can name, opened before or after 0003 and 0005 were applied here."""
    from tap_auth.actors import BOOTLOADER, get_builtin_actor
    from tap_grid.batch import create_batch

    batch = create_batch(source="test:run-versions", actor=get_builtin_actor(BOOTLOADER), name=f"flip {label}")
    if before_the_upgrade:
        with below_pipeline_write(version_migration.WRITER):
            Entity._base_manager.filter(pk=batch.entity_id).update(created_at=_upgraded_at() - timedelta(days=1))
    return str(batch.entity_id)


def _wrote(batch_id: str, job_id: uuid.UUID, *, before_the_upgrade: bool, event_type: str = "update") -> None:
    """The record of ``batch_id`` writing the job: the event that dates what it asserted there."""
    from tap_grid.models import Batch

    event = BatchEvent.objects.create(
        batch=cast("Any", Batch).all_objects.get(entity_id=uuid.UUID(batch_id)),
        event_type=event_type,
        entity_id=job_id,
        entity_type="collection_job",
        model_name="CollectionJob",
    )
    if before_the_upgrade:
        BatchEvent.objects.filter(pk=event.pk).update(timestamp=_upgraded_at() - timedelta(hours=1))


@pytest.fixture
def legacy() -> dict[str, str]:
    """Batches from before the upgrade, one per field a version 3 job's FLIP map named."""
    return {name: _batch(name, before_the_upgrade=True) for name in ("started", "enqueued", "status", "summary")}


@pytest.fixture(scope="module")
def historical(django_db_setup: Any, django_db_blocker: Any) -> Any:
    """The models as a migration sees them at 0011: what the adapter reads and writes rows through."""
    with django_db_blocker.unblock():
        loader = MigrationLoader(connection)
    return loader.project_state(("tap_cares", "0011_collection_job_version_6")).apps


def _job_from_before_the_run_convention(historical: Any, legacy: dict[str, str]) -> uuid.UUID:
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
        flip_map={
            "started_at": legacy["started"],
            "enqueued_at": legacy["enqueued"],
            "status": legacy["status"],
            "summary": legacy["summary"],
        }
    )
    for batch_id in legacy.values():
        _wrote(batch_id, job_id, before_the_upgrade=True)
    return job_id


def _job_written_since_the_upgrade(historical: Any, flip_map: dict[str, Any]) -> uuid.UUID:
    """A job a grid upgraded at v0.6.4 has run since: every entry already means today's field."""
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        "collection_job",
        {
            "name": "ran after v0.6.4",
            "status": "complete",
            "conclusion": "complete",
            "run_mode": "full",
        },
    )
    assert result.success, result.errors
    job_id = uuid.UUID(str(result.entity_id))
    historical.get_model("tap_cares", "CollectionJob").objects.filter(entity_id=job_id).update(flip_map=flip_map)
    held = {str(pk) for pk in Entity._base_manager.filter(entity_type="batch").values_list("pk", flat=True)}
    for batch_id in sorted({value for value in flip_map.values() if value in held}):
        _wrote(batch_id, job_id, before_the_upgrade=False)
    return job_id


def _lag(type_slug: str, version: int) -> None:
    """Put the catalog where a grid created before v0.6.4 has it."""
    with transaction.atomic():
        model_version.set_applied_version(type_slug, version)


def _row(job_id: uuid.UUID) -> Any:
    return cast("Any", CollectionJob).all_objects.get(entity_id=job_id)


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_lagging_grid_is_recorded_at_the_versions_its_rows_already_hold(
    historical: Any, legacy: dict[str, str]
) -> None:
    job_id = _job_from_before_the_run_convention(historical, legacy)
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
        "task_started_at": legacy["started"],
        "started_at": legacy["enqueued"],
        "enqueued_at": legacy["enqueued"],
        "status": legacy["status"],
        "conclusion": legacy["status"],
    }
    changed = {
        name for name, value in before.items() if getattr(after, name) != value and name not in ("flip_map", "batch_id")
    }
    assert changed == set(), "no value of the row is converted a second time"
    events = BatchEvent.objects.filter(entity_id=job_id, metadata__reason=version_migration.REASON)
    assert sorted(e.metadata["to_version"] for e in events) == [4, 5], "each carried version is on the record"


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_job_written_since_the_upgrade_keeps_its_own_entries(historical: Any, legacy: dict[str, str]) -> None:
    """The catalog says 3 for the type, and says nothing about a row: each entry is placed by its batch."""
    old_job = _job_from_before_the_run_convention(historical, legacy)
    current = {
        name: _batch(f"since {name}", before_the_upgrade=False)
        for name in ("started_at", "task_started_at", "enqueued_at", "status", "conclusion")
    }
    new_job = _job_written_since_the_upgrade(historical, dict(current))
    _lag("collection_job", 3)

    with transaction.atomic():
        RECORDED.forwards(historical, None)

    assert _row(new_job).flip_map == current, "the task's start and the run's start keep their own sources"
    assert _row(old_job).flip_map["task_started_at"] == legacy["started"], "the old job beside it is still carried"
    assert not BatchEvent.objects.filter(entity_id=new_job, metadata__reason=version_migration.REASON).exists(), (
        "a row nothing is carried on is not written"
    )


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_job_from_before_that_was_written_again_since_is_carried_entry_by_entry(
    historical: Any, legacy: dict[str, str]
) -> None:
    """A job open across the upgrade and closed after it: old entries move, the close's entries stand."""
    job_id = _job_from_before_the_run_convention(historical, legacy)
    closed = {name: _batch(f"close {name}", before_the_upgrade=False) for name in ("status", "conclusion")}
    historical.get_model("tap_cares", "CollectionJob").objects.filter(entity_id=job_id).update(
        flip_map={"started_at": legacy["started"], "enqueued_at": legacy["enqueued"], **closed}
    )
    for batch_id in closed.values():
        _wrote(batch_id, job_id, before_the_upgrade=False)
    _lag("collection_job", 3)

    with transaction.atomic():
        RECORDED.forwards(historical, None)

    assert _row(job_id).flip_map == {
        "task_started_at": legacy["started"],
        "started_at": legacy["enqueued"],
        "enqueued_at": legacy["enqueued"],
        # The close asserted both under today's names; no older status is left to derive from.
        "status": closed["status"],
        "conclusion": closed["conclusion"],
    }


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_batch_opened_before_the_upgrade_that_wrote_the_row_after_it_keeps_its_entries(historical: Any) -> None:
    """A batch's age is not the age of what it asserted (PR# 1715 - tap, Codex).

    A run opens its lifecycle batch at kickoff and writes through it until it ends. Here that
    batch is from before the upgrade and its only write to the job is after it: the entries were
    written under today's field names and must stand, whatever the batch's own creation time.
    """
    lifecycle = _batch("lifecycle, opened before", before_the_upgrade=True)
    current = {"started_at": lifecycle, "task_started_at": lifecycle, "status": lifecycle, "conclusion": lifecycle}
    job_id = _job_written_since_the_upgrade(historical, dict(current))
    _lag("collection_job", 3)

    with transaction.atomic():
        RECORDED.forwards(historical, None)

    assert _row(job_id).flip_map == current, "an old batch that wrote after the upgrade asserted today's fields"


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_the_report_counts_what_changed_apart_from_what_was_old_enough(historical: Any, legacy: dict[str, str]) -> None:
    """Four entries predate the conversion; version 4's declaration changes two names of the map."""
    job_id = _job_from_before_the_run_convention(historical, legacy)
    _lag("collection_job", 3)

    with transaction.atomic():
        report = version_migration.apply_version(
            historical, None, "collection_job", to_version=4, carried_by="tap_cares.0003_collection_job_run_states"
        )

    assert _row(job_id).flip_map == {
        "task_started_at": legacy["started"],  # added: derived from version 3's `started_at`
        "started_at": legacy["enqueued"],  # now names another batch: derived from `enqueued_at`
        "enqueued_at": legacy["enqueued"],  # as it was
        "status": legacy["status"],  # as it was
        "summary": legacy["summary"],  # as it was: version 5 drops it, not 4
    }
    assert (report.flip_dated_before, report.flip_moved, report.flip_unplaced) == (4, 2, 0)


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_batch_that_wrote_the_row_on_both_sides_of_the_upgrade_is_not_dated(
    historical: Any, legacy: dict[str, str]
) -> None:
    """The lifecycle batch of a job open across the upgrade: its entries are left, and counted.

    The same batch asserted the job's fields before the conversion and again after it. Nothing
    on the grid says which of its entries is from which write, so none is moved; the entries of
    the batches that wrote only before still are.
    """
    job_id = _job_from_before_the_run_convention(historical, legacy)
    # The batch behind `started_at` and `status` writes the job once more, after the upgrade.
    historical.get_model("tap_cares", "CollectionJob").objects.filter(entity_id=job_id).update(
        flip_map={"started_at": legacy["started"], "status": legacy["started"], "enqueued_at": legacy["enqueued"]}
    )
    _wrote(legacy["started"], job_id, before_the_upgrade=False)
    _lag("collection_job", 3)

    with transaction.atomic():
        report = version_migration.apply_version(
            historical, None, "collection_job", to_version=4, carried_by="tap_cares.0003_collection_job_run_states"
        )

    assert _row(job_id).flip_map == {
        # Left exactly as they were: the batch wrote the job before and after.
        "started_at": legacy["started"],
        "status": legacy["started"],
        # The kickoff's batch wrote only before, so its entry is carried: version 4 derives nothing
        # onto `enqueued_at`, and `started_at` keeps the standing entry over the derived one.
        "enqueued_at": legacy["enqueued"],
    }
    # One entry is old enough to carry (`enqueued_at`), and carrying it changes nothing: the step
    # derives nothing onto it and the standing `started_at` keeps its field. So the map is the
    # one above, and the count of entries changed is 0, not 1.
    assert (report.flip_dated_before, report.flip_moved, report.flip_unplaced) == (1, 0, 2)
    assert "could not be dated" in report.note
    assert "2 whose batch wrote the row on both sides" in report.note


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_an_entry_that_names_no_batch_the_grid_holds_is_left_and_counted(historical: Any) -> None:
    gone = str(uuid.uuid4())
    job_id = _job_written_since_the_upgrade(historical, {"started_at": gone, "enqueued_at": "not an id"})
    _lag("collection_job", 3)

    with transaction.atomic():
        report = version_migration.apply_version(
            historical, None, "collection_job", to_version=4, carried_by="tap_cares.0003_collection_job_run_states"
        )

    assert _row(job_id).flip_map == {"started_at": gone, "enqueued_at": "not an id"}
    assert (report.flip_dated_before, report.flip_moved, report.flip_unplaced) == (0, 0, 2)
    assert "left as they are" in report.note
    assert "2 with no record of their batch writing the row" in report.note


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_the_migration_says_what_it_moved_and_what_it_left(
    historical: Any, legacy: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """The repair's report reaches the log, one line per version recorded (PR# 1715 - tap, Codex).

    The migration used to drop what the adapter returned, so entries it could not date were left
    with no word to the operator. An undated entry does not fail the migration: it is counted, and
    its line is a warning.
    """
    import logging

    job_id = _job_from_before_the_run_convention(historical, legacy)
    # The batch behind `started_at` and `status` writes the job once more, after the upgrade.
    historical.get_model("tap_cares", "CollectionJob").objects.filter(entity_id=job_id).update(
        flip_map={"started_at": legacy["started"], "status": legacy["started"], "enqueued_at": legacy["enqueued"]}
    )
    _wrote(legacy["started"], job_id, before_the_upgrade=False)
    _lag("collection_job", 3)
    _lag("emission_job", 1)

    with caplog.at_level(logging.INFO), transaction.atomic():
        RECORDED.forwards(historical, None)

    said = {
        (r.args[0], r.args[1]): r  # type: ignore[index]
        for r in caplog.records
        if r.name == RECORDED.__name__ and r.getMessage().startswith("[bd6e]")
    }
    assert sorted(said) == [("collection_job", 4), ("collection_job", 5), ("emission_job", 2)]
    to_4 = said["collection_job", 4]
    assert to_4.levelno == logging.WARNING, "an entry left undated is a warning"
    assert "1 row(s) read" in to_4.getMessage()
    assert "1 FLIP entr(ies) dated before the conversion, 0 changed, 2 left undated" in to_4.getMessage()
    assert "whose batch wrote the row on both sides of the conversion" in to_4.getMessage()
    assert said["emission_job", 2].levelno == logging.INFO
    assert "0 FLIP entr(ies) dated before the conversion, 0 changed, 0 left undated" in said["emission_job", 2].getMessage()
    # The adapter's own line carries the same counts and the note.
    own = [r.getMessage() for r in caplog.records if r.name == version_migration.__name__ and "[5f1a]" in r.getMessage()]
    assert any(
        "FLIP entries dated before the conversion 1, changed 0, left undated 2" in line and "could not be dated" in line
        for line in own
    ), own
    assert model_version.applied_version("collection_job") == 5, "undated entries do not fail the migration"


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_carrying_migration_this_database_never_applied_is_refused(historical: Any) -> None:
    _job_written_since_the_upgrade(historical, {})
    _lag("collection_job", 3)
    with pytest.raises(version_migration.VersionMigrationRefused, match="no record of applying"), transaction.atomic():
        version_migration.apply_version(
            historical, None, "collection_job", to_version=4, carried_by="tap_cares.0003_no_such_migration"
        )
    assert model_version.applied_version("collection_job") == 3


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_the_next_version_then_applies_where_it_aborted_before(historical: Any, legacy: dict[str, str]) -> None:
    _job_from_before_the_run_convention(historical, legacy)
    _lag("collection_job", 3)
    with pytest.raises(version_migration.VersionMigrationRefused, match="rows are at version 3"), transaction.atomic():
        VERSION_6.forwards(historical, None)

    with transaction.atomic():
        RECORDED.forwards(historical, None)
        VERSION_6.forwards(historical, None)
    assert model_version.applied_version("collection_job") == 6


@pytest.mark.spec("req-grid-entity-model-version-34")
def test_a_grid_created_at_the_declared_versions_is_left_alone(historical: Any, legacy: dict[str, str]) -> None:
    job_id = _job_from_before_the_run_convention(historical, legacy)
    flip = _row(job_id).flip_map
    with transaction.atomic():
        RECORDED.forwards(historical, None)
    assert model_version.applied_version("collection_job") == 6
    assert _row(job_id).flip_map == flip, "a grid already past the version has nothing carried"
    assert not BatchEvent.objects.filter(entity_id=job_id, metadata__reason=version_migration.REASON).exists()
