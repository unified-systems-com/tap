"""The FLIP cutover pass (req-grid-flip-nested rule 12, "Existing rows"; owner rulings Q383a, Q387a).

Every key existing before per-key ownership whose batch is unknown gets the FLIP migration owner,
once per grid, in the yielded form, so a source that reloads the same value takes it back.
"""

from __future__ import annotations

import uuid

import pytest
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap_auth.actors import FLIP_MIGRATION, acting_as, get_builtin_actor
from tap_auth.errors import UnguardedOperation
from tap_grid.caller_context import CallerContext
from tap_grid.flip_cutover import BATCH_SOURCE, CutoverReport, run_flip_cutover
from tap_grid.flip_keys import SPINE_DIMENSIONS
from tap_grid.models import Batch, BatchEvent, Entity
from tap_grid.tests.test_flip_nested import _import, _node, _row, dims, tracked  # noqa: F401 (fixtures)
from tap_grid.write_guard import below_pipeline_write

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.spec("req-grid-flip-nested-23"),
    pytest.mark.usefixtures("tracked", "dims"),
]


def _mark_opened_before_cutover(batch_entity_id: str) -> None:
    """As migration 0005 marks every batch it finds: through the column, which no service writes."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("UPDATE tap_batch SET opened_before_cutover = true WHERE entity_id = %s", [batch_entity_id])


def _cutover() -> CutoverReport:
    owner = get_builtin_actor(FLIP_MIGRATION)
    with acting_as(owner):
        return run_flip_cutover(caller_context=CallerContext(user=owner))


def _old_and_new_keys() -> tuple[str, str, str]:
    """A node whose `a` and a dimension were set before the cutover, and whose `k` after it."""
    nid = str(uuid.uuid4())
    old = _import("b", [_node(nid, {"tags": {"a": 1}}, dimensions={"flipnest.region": "eu"})])
    _mark_opened_before_cutover(old)
    new = _import("c", [_node(nid, {"tags": {"a": 1, "k": 2}}, dimensions={"flipnest.region": "eu"})])
    return nid, old, new


def test_the_pass_gives_every_pre_cutover_key_the_owner_yielded() -> None:
    nid, _old, new = _old_and_new_keys()
    before = _row(nid)
    [dim_key] = list(before.flip_map[SPINE_DIMENSIONS])
    version, history = before.entity.version, before.history.count()

    report = _cutover()
    assert report.ran
    owner_entry = {"batch": report.batch_id, "yielded": True}
    row = _row(nid)
    assert row.flip_map["tags"]["a"] == owner_entry
    assert row.flip_map["tags"]["k"] == new  # a post-cutover batch keeps its source
    assert row.flip_map[SPINE_DIMENSIONS][dim_key] == owner_entry
    assert row.tags == {"a": 1, "k": 2}
    assert (row.entity.version, row.history.count()) == (version, history)
    [event] = BatchEvent.objects.filter(batch__entity_id=str(report.batch_id), entity_id=uuid.UUID(nid))
    assert event.event_type == "maintenance"
    assert event.metadata["keys"] == {"tags": ["a"], SPINE_DIMENSIONS: [dim_key]}
    batch = Batch.all_objects.get(entity_id=report.batch_id)
    assert batch.source == BATCH_SOURCE
    assert batch.write_identity["kind"] == "user"  # the owner, a program actor no other writer runs as


def test_a_second_run_opens_no_batch_and_writes_nothing() -> None:
    nid, _old, _new = _old_and_new_keys()
    first = _cutover()
    after_first = _row(nid).flip_map
    second = _cutover()
    assert not second.ran and second.batch_id is None
    assert Batch.all_objects.filter(source=BATCH_SOURCE).count() == 1
    assert _row(nid).flip_map == after_first
    assert first.ran


def test_a_reloading_source_takes_its_key_back() -> None:
    nid, _old, _new = _old_and_new_keys()
    _cutover()
    reload = _import("b", [_node(nid, {"tags": {"a": 1, "k": 2}}, dimensions={"flipnest.region": "eu"})])
    row = _row(nid)
    assert row.flip_map["tags"]["a"] == reload
    assert set(row.flip_map[SPINE_DIMENSIONS].values()) == {reload}


def test_the_writer_writes_flip_map_on_a_typed_row_and_nothing_else() -> None:
    nid = str(uuid.uuid4())
    _import("b", [_node(nid, {"tags": {"a": 1}})])
    row = _row(nid)
    owner = get_builtin_actor(FLIP_MIGRATION)
    with acting_as(owner):
        _granted_write(lambda: PgNode.objects.filter(pk=row.pk).update(flip_map={"tags": {}}))
        for forbidden in (
            lambda: PgNode.objects.filter(pk=row.pk).update(**{"tags": {}}),
            lambda: Entity.objects.filter(pk=row.entity_id).update(name="no"),
            lambda: Batch.all_objects.filter(pk=row.entity_id).update(flip_map={}),
        ):
            with pytest.raises(UnguardedOperation):
                _granted_write(forbidden)


def _granted_write(write: object) -> object:
    from tap_auth.capabilities import WRITE_CAPABILITY
    from tap_auth.enforcement import requires_capability

    @requires_capability(WRITE_CAPABILITY, operation="test_flip_cutover.write")
    def _run() -> object:
        with below_pipeline_write("flip_cutover"):
            return write()  # type: ignore[operator]

    return _run()
