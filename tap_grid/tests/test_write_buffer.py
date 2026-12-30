"""The per-operation engine buffers its batch events (req-grid-service-batch-setbased rules 15, 16).

Two things are held here. First, what the buffer does: one insert for a plain batch's events,
and a flush before anything that could read them or must land after them. Second, the
differential: every scenario is run once with ``TAP_GRID_WRITE_ENGINE=per_row``, the pipeline as
it was, and once buffered, from the same starting grid, and the results and the rows left in
every table must be the same, generated ids and timestamps excepted.

All three buffers are held here: batch events, observe stamps and history rows.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction
from django.db.models import QuerySet
from django.db.models.signals import post_save
from django.test.utils import CaptureQueriesContext
from tap_plugin.grid_fixtures.models.pg_hub import PgHub
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap_grid import write_buffer
from tap_grid.caller_context import CallerContext
from tap_grid.models import BatchEvent, Dimension, Edge, Entity
from tap_grid.service_types import BatchWriteResult, CollectionWindow, WriteOperation
from tap_grid.services import create_node, write_batch

pytestmark = pytest.mark.django_db

NODE = "grid_fixtures__node"
HUB = "grid_fixtures__hub"
LINK = "PG_LINKS__grid_fixtures"
EVENT_TABLE = BatchEvent._meta.db_table


def _id(n: int) -> str:
    """A fixed id, so two runs of one scenario write the same rows."""
    return str(uuid.UUID(int=0x0F00D000_0000_7000_8000_000000000000 + n))


def _ctx(n: int = 0) -> CallerContext:
    return CallerContext(batch_id=_id(9000 + n))


def _create(n: int, name: str, type_slug: str = NODE, **payload: Any) -> WriteOperation:
    return WriteOperation(verb="create_node", type_slug=type_slug, payload={"name": name, **payload}, entity_id=_id(n))


def _patch(n: int, **payload: Any) -> WriteOperation:
    return WriteOperation(verb="patch_node", target=_id(n), payload=payload)


def _window(hour: int) -> CollectionWindow:
    start = datetime(2026, 12, 1, hour, 0, tzinfo=UTC)
    return CollectionWindow(start=start, end=start + timedelta(minutes=5))


def _observe(n: int, name: str, window: CollectionWindow | None = None) -> WriteOperation:
    """A patch that restates what the row holds: a re-observation that changes nothing."""
    return WriteOperation(verb="patch_node", target=_id(n), payload={"name": name}, collected=window)


def _edge(n: int, a: int, b: int) -> WriteOperation:
    return WriteOperation(verb="create_edge", edge_type=LINK, from_target=_id(a), to_target=_id(b), entity_id=_id(n))


def _delete(n: int) -> WriteOperation:
    return WriteOperation(verb="delete_node", target=_id(n), reason="operator")


def _run(ops: list[WriteOperation], *, batch: int = 0, dry_run: bool = False) -> BatchWriteResult:
    return write_batch(ops, caller_context=_ctx(batch), dry_run=dry_run)


def _stamp_updates(captured: CaptureQueriesContext) -> list[str]:
    spine = Entity._meta.db_table
    return [
        q["sql"]
        for q in captured
        if q["sql"].startswith(f'UPDATE "{spine}"') and '"last_observed_batch_id" =' in q["sql"].split("WHERE")[0]
    ]


def _event_inserts(captured: CaptureQueriesContext) -> list[str]:
    return [q["sql"] for q in captured if q["sql"].startswith(f'INSERT INTO "{EVENT_TABLE}"')]


def _events(batch: int = 0) -> list[tuple[str, str]]:
    rows = BatchEvent.objects.filter(batch__entity_id=_id(9000 + batch)).order_by("timestamp", "id")
    return [(row.event_type, str(row.entity_id)) for row in rows]


@pytest.fixture
def per_row(settings: Any) -> None:
    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_PER_ROW


def _history_inserts(captured: CaptureQueriesContext, model: Any) -> list[str]:
    table = model.history.model._meta.db_table
    return [q["sql"] for q in captured if q["sql"].startswith(f'INSERT INTO "{table}"')]


def _break_history_insert(monkeypatch: pytest.MonkeyPatch, entity: str) -> None:
    """Make the insert of the history row of `entity` fail, singly and in bulk."""
    from django.db import models as django_models

    real_save = django_models.Model.save
    real_bulk = QuerySet.bulk_create

    def broken(row: Any) -> bool:
        return type(row).__name__.startswith("Historical") and str(getattr(row, "entity_id", "")) == entity

    def failing_save(self: Any, *args: Any, **kwargs: Any) -> Any:
        if broken(self):
            raise RuntimeError("the history table refused the row")
        return real_save(self, *args, **kwargs)

    def failing_bulk(self: Any, objs: Any, *args: Any, **kwargs: Any) -> Any:
        objs = list(objs)
        if any(broken(row) for row in objs):
            raise RuntimeError("the history table refused the rows")
        return real_bulk(self, objs, *args, **kwargs)

    monkeypatch.setattr(django_models.Model, "save", failing_save)
    monkeypatch.setattr(QuerySet, "bulk_create", failing_bulk)


def _break_event_insert(monkeypatch: pytest.MonkeyPatch, entity: str | None, *, bulk_only: bool = False) -> None:
    """Make the insert of the event for `entity` fail (every event when None), on both paths."""
    real_save = BatchEvent.save
    real_bulk = QuerySet.bulk_create

    def broken(event: Any) -> bool:
        return entity is None or str(event.entity_id) == entity

    def failing_save(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not bulk_only and broken(self):
            raise RuntimeError("event store unavailable")
        return real_save(self, *args, **kwargs)

    def failing_bulk(self: Any, objs: Any, *args: Any, **kwargs: Any) -> Any:
        objs = list(objs)
        if self.model is BatchEvent and any(broken(event) for event in objs):
            raise RuntimeError("the bulk statement was refused")
        return real_bulk(self, objs, *args, **kwargs)

    monkeypatch.setattr(BatchEvent, "save", failing_save)
    monkeypatch.setattr(QuerySet, "bulk_create", failing_bulk)


# --- what the buffer does ------------------------------------------------------------------


@pytest.mark.spec("req-grid-service-batch-setbased-16")
def test_a_plain_batch_inserts_its_events_in_one_statement_however_many_operations() -> None:
    def inserts(count: int, batch: int) -> int:
        ops = [_create(batch * 100 + i, f"n{batch}-{i}") for i in range(count)]
        with CaptureQueriesContext(connection) as captured:
            result = _run(ops, batch=batch)
        assert result.success, result.errors
        assert (result.engine, result.engine_reason) == ("per_operation", "")
        assert len(_events(batch)) == count
        return len(_event_inserts(captured))

    assert inserts(3, 1) == 1
    assert inserts(12, 2) == 1


def test_per_row_inserts_each_event_at_its_own_operation(per_row: None) -> None:
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(i, f"n{i}") for i in range(4)])
    assert result.success, result.errors
    assert (result.engine, result.engine_reason) == ("per_operation", "forced")
    assert len(_event_inserts(captured)) == 4


def test_buffered_events_keep_their_operation_order_and_their_kind() -> None:
    assert _run([_create(1, "a", kind="up"), _create(2, "b")], batch=1).success
    result = _run([_create(3, "c"), _patch(1, kind="down"), _patch(2, name="b"), _edge(4, 3, 1)], batch=2)
    assert result.success, result.errors
    assert _events(2) == [("create", _id(3)), ("update", _id(1)), ("observe", _id(2)), ("link", _id(4))]


def test_the_events_are_inserted_in_chunks_under_the_bind_parameter_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid import set_lookup

    monkeypatch.setattr(set_lookup, "MAX_BIND_PARAMETERS", 2 * len(BatchEvent._meta.concrete_fields))
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(i, f"n{i}") for i in range(5)])
    assert result.success, result.errors
    assert len(_event_inserts(captured)) == 3
    assert len(_events()) == 5


@pytest.mark.spec("req-grid-service-batch-setbased-16")
def test_history_rows_are_inserted_in_one_statement_per_type_however_many_operations() -> None:
    def inserts(count: int, batch: int) -> tuple[int, int, int]:
        ops = [_create(batch * 100 + i, f"n{batch}-{i}") for i in range(count)]
        ops += [_create(batch * 100 + 50 + i, f"h{batch}-{i}", HUB) for i in range(count)]
        ops += [_edge(batch * 100 + 80 + i, batch * 100 + i, batch * 100 + 50 + i) for i in range(count)]
        with CaptureQueriesContext(connection) as captured:
            result = _run(ops, batch=batch)
        assert result.success, result.errors
        assert PgNode.history.filter(entity_id__in=[_id(batch * 100 + i) for i in range(count)]).count() == count
        return (
            len(_history_inserts(captured, PgNode)),
            len(_history_inserts(captured, PgHub)),
            len(_history_inserts(captured, Edge)),
        )

    assert inserts(3, 1) == (1, 1, 1)
    assert inserts(12, 2) == (1, 1, 1)


def _fresh_history_row(model: Any = PgNode, *, from_recorder: bool = True) -> Any:
    """A history row of an existing object, reset so that saving it inserts a new row.

    `from_recorder` gives it the mark the recorder's `pre_create_historical_record` leaves.
    """
    row = model.history.model.objects.order_by("history_id").first()
    assert row is not None
    row.pk = None
    row._state.adding = True
    if from_recorder:
        row._tap_recorder_insert = True
    return row


def test_only_the_recorders_plain_insert_of_the_operations_type_waits() -> None:
    """Every other history save is written at once: another caller's, another model's, a named database's."""
    assert _run([_create(1, "a"), _create(2, "h", HUB)]).success
    history = PgNode.history.model
    buffer = write_buffer.WriteBuffer(stamp_writer=lambda *args: None)
    with transaction.atomic(), write_buffer.buffering(buffer):
        buffer.start_operation(0)
        buffer.before_write("create_node", PgNode)
        before = history.objects.count()

        _fresh_history_row().save(using="default")
        assert (history.objects.count(), len(buffer)) == (before + 1, 0)

        _fresh_history_row(from_recorder=False).save()
        assert (history.objects.count(), len(buffer)) == (before + 2, 0)

        hubs = PgHub.history.model.objects.count()
        _fresh_history_row(PgHub).save()
        assert (PgHub.history.model.objects.count(), len(buffer)) == (hubs + 1, 0)

        _fresh_history_row().save()
        assert (history.objects.count(), len(buffer)) == (before + 2, 1)
        transaction.set_rollback(True)


def test_buffered_history_rows_are_inserted_on_the_database_they_were_admitted_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A router that answers differently without a row cannot move the bulk insert elsewhere."""
    from django.db import router

    asked: list[bool] = []

    class _Fickle:
        def db_for_write(self, model: Any, **hints: Any) -> str | None:
            if model is not PgNode.history.model:
                return None
            asked.append("instance" in hints)
            return "default" if "instance" in hints else "elsewhere"

    monkeypatch.setattr(router, "routers", [_Fickle()])
    before = PgNode.history.model.objects.using("default").count()
    result = _run([_create(i, f"n{i}") for i in range(3)])
    assert result.success, result.errors
    assert PgNode.history.model.objects.using("default").count() == before + 3
    assert asked and all(asked), "the router is only ever asked with the row in hand"


def test_rows_of_a_bulk_insert_that_was_rolled_back_are_written_once_by_the_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One history model's bulk insert succeeds, the next one's fails: the savepoint undoes both.

    The first model's row objects come out of the rolled-back insert already holding the ids the
    database gave them. The row-by-row fallback writes those same objects; each must land once.
    """
    real_bulk = QuerySet.bulk_create
    seen: list[str] = []

    def failing_bulk(self: Any, objs: Any, *args: Any, **kwargs: Any) -> Any:
        objs = list(objs)
        if objs and type(objs[0]) is PgHub.history.model:
            seen.append("hub history refused")
            raise RuntimeError("the hub history table refused the bulk statement")
        done = real_bulk(self, objs, *args, **kwargs)
        if objs and type(objs[0]) is PgNode.history.model:
            assert all(row.pk is not None for row in objs)
            seen.append("node history inserted in bulk")
        return done

    monkeypatch.setattr(QuerySet, "bulk_create", failing_bulk)
    with caplog.at_level(logging.WARNING):
        result = _run([_create(1, "a"), _create(2, "b"), _create(3, "h", HUB)])
    assert result.success, result.errors
    assert seen == ["node history inserted in bulk", "hub history refused"], (
        "the node rows must have been inserted in bulk, and hold their ids, before the hub insert was refused"
    )
    for model, entity in ((PgNode, _id(1)), (PgNode, _id(2)), (PgHub, _id(3))):
        assert model.history.model.objects.filter(entity_id=entity).count() == 1
    assert [r for r in caplog.records if "[7c1e]" in r.getMessage()]


def test_nothing_is_taken_between_a_flush_and_the_next_operations_writes() -> None:
    assert _run([_create(1, "a")]).success
    history = PgNode.history.model
    buffer = write_buffer.WriteBuffer(stamp_writer=lambda *args: None)
    with transaction.atomic(), write_buffer.buffering(buffer):
        buffer.start_operation(0)
        buffer.before_write("create_node", PgNode)
        before = history.objects.count()
        _fresh_history_row().save()
        buffer.flush()
        assert (history.objects.count(), len(buffer)) == (before + 1, 0)
        assert not buffer.accepting

        _fresh_history_row().save()
        assert (history.objects.count(), len(buffer)) == (before + 2, 0)
        transaction.set_rollback(True)


def test_a_buffered_history_row_holds_its_json_values_as_they_were_at_its_operation() -> None:
    """The recorder copies by reference; a dict changed in place before the flush must not reach the row."""
    assert _run([_create(1, "a")]).success
    buffer = write_buffer.WriteBuffer(stamp_writer=lambda *args: None)
    with transaction.atomic(), write_buffer.buffering(buffer):
        buffer.start_operation(0)
        buffer.before_write("create_node", PgNode)
        row = _fresh_history_row()
        shared = {"seen": "at the operation"}
        row.spine_dimensions = shared
        row.save()
        shared["seen"] = "changed before the flush"
        buffer.flush()
        stored = PgNode.history.model.objects.get(pk=row.pk)
        assert stored.spine_dimensions == {"seen": "at the operation"}
        transaction.set_rollback(True)


def test_a_type_whose_history_tracks_many_to_many_fields_is_not_buffered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recorder writes those rows straight after the history row's save, and they point at it."""
    from tap_grid.models import BASE_HISTORY

    assert write_buffer.own_behaviour(PgHub) is None
    monkeypatch.setattr(BASE_HISTORY, "get_m2m_fields_from_model", lambda model: [object()] if model is PgHub else [])
    assert write_buffer.own_behaviour(PgHub) == "history_m2m"
    assert write_buffer.own_behaviour(PgNode) is None


def test_per_row_inserts_each_history_row_at_its_own_operation(per_row: None) -> None:
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(i, f"n{i}") for i in range(4)])
    assert result.success, result.errors
    assert len(_history_inserts(captured, PgNode)) == 4


@pytest.mark.spec("req-grid-service-batch-setbased-16")
def test_each_history_row_holds_the_values_of_its_own_operation() -> None:
    """One object written three times in a batch: three history rows, each with that write's values."""
    result = _run(
        [
            _create(1, "a", kind="first"),
            _create(2, "b"),
            _patch(1, kind="second"),
            _create(3, "c"),
            _patch(1, kind="third", name="a3"),
        ]
    )
    assert result.success, result.errors
    rows = PgNode.history.filter(entity_id=_id(1)).order_by("history_date", "history_id")
    assert [(r.history_type, r.name, r.kind) for r in rows] == [
        ("+", "a", "first"),
        ("~", "a", "second"),
        ("~", "a3", "third"),
    ]
    # Each row also carries the batch that wrote it, set at its operation by the history filler.
    assert {r.batch_id for r in rows} == {_id(9000)}
    assert [r.history_date for r in rows] == sorted(r.history_date for r in rows)


def test_history_rows_are_inserted_in_chunks_under_the_bind_parameter_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid import set_lookup

    width = len(PgNode.history.model._meta.concrete_fields)
    monkeypatch.setattr(set_lookup, "MAX_BIND_PARAMETERS", 2 * width)
    monkeypatch.setattr(write_buffer, "_events_per_statement", lambda: 5)
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(i, f"n{i}") for i in range(5)])
    assert result.success, result.errors
    assert len(_history_inserts(captured, PgNode)) == 3
    assert PgNode.history.filter(entity_id__in=[_id(i) for i in range(5)]).count() == 5


def test_a_history_row_that_cannot_be_written_is_reported_on_its_own_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _break_history_insert(monkeypatch, _id(2))
    result = _run([_create(1, "a"), _create(2, "b"), _create(3, "c")])
    assert not result.success
    assert [r.success for r in result.results] == [True, False]
    assert result.results[1].errors[0].code == "internal_error"
    assert not Entity.objects.filter(pk__in=[_id(1), _id(2), _id(3)]).exists()
    assert not PgNode.history.filter(entity_id__in=[_id(1), _id(2), _id(3)]).exists()


@pytest.mark.spec("req-grid-service-batch-setbased-16")
def test_unchanged_observations_are_stamped_by_one_update_per_collection_window() -> None:
    names = {i: f"n{i}" for i in range(12)}
    assert _run([_create(i, name) for i, name in names.items()], batch=1).success

    def stamps(ops: list[WriteOperation], batch: int) -> int:
        with CaptureQueriesContext(connection) as captured:
            result = _run(ops, batch=batch)
        assert result.success, result.errors
        assert all(r.state == "unchanged" for r in result.results)
        return len(_stamp_updates(captured))

    assert stamps([_observe(i, names[i]) for i in range(3)], 2) == 1
    assert stamps([_observe(i, names[i]) for i in range(12)], 3) == 1
    # Two windows in one batch: one UPDATE each, and every row carries its own window.
    mixed = [_observe(i, names[i], _window(8 if i % 2 else 9)) for i in range(12)]
    assert stamps(mixed, 4) == 2
    rows = {str(e.pk): e for e in Entity.objects.filter(pk__in=[_id(i) for i in range(12)])}
    for i in range(12):
        row = rows[_id(i)]
        assert str(row.last_observed_batch_id) == _id(9004)
        assert row.collected_start == _window(8 if i % 2 else 9).start
    # Rows of one window share one write time: one statement wrote them.
    assert len({rows[_id(i)].last_observed_at for i in range(0, 12, 2)}) == 1


def test_per_row_stamps_each_observation_at_its_own_operation(per_row: None) -> None:
    assert _run([_create(i, f"n{i}") for i in range(3)], batch=1).success
    with CaptureQueriesContext(connection) as captured:
        result = _run([_observe(i, f"n{i}") for i in range(3)], batch=2)
    assert result.success, result.errors
    assert len(_stamp_updates(captured)) == 3


def test_the_stamps_are_written_in_chunks_under_the_bind_parameter_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid import set_lookup

    assert _run([_create(i, f"n{i}") for i in range(5)], batch=1).success
    # Wide enough for one insert of all five events, narrow enough to split five ids into three.
    monkeypatch.setattr(set_lookup, "MAX_BIND_PARAMETERS", write_buffer.STAMP_SET_PARAMETERS + 2)
    monkeypatch.setattr(write_buffer, "_events_per_statement", lambda: 5)
    with CaptureQueriesContext(connection) as captured:
        result = _run([_observe(i, f"n{i}") for i in range(5)], batch=2)
    assert result.success, result.errors
    assert len(_stamp_updates(captured)) == 3
    assert Entity.objects.filter(last_observed_batch_id=_id(9002)).count() == 5


def test_a_stamp_that_cannot_be_written_is_reported_on_its_own_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run([_create(i, f"n{i}") for i in range(3)], batch=1).success
    import tap_grid.services as services

    pipeline = services._impl
    real = pipeline._write_observe_stamp

    def failing(entity_ids: list[Any], *args: Any) -> None:
        if uuid.UUID(_id(1)) in [uuid.UUID(str(e)) for e in entity_ids]:
            raise RuntimeError("the spine refused the stamp")
        real(entity_ids, *args)

    monkeypatch.setattr(pipeline, "_write_observe_stamp", failing)
    result = _run([_observe(0, "n0"), _observe(1, "n1"), _observe(2, "n2")], batch=2)
    assert not result.success
    assert [r.success for r in result.results] == [True, False]
    # The code the unbuffered pipeline gives a stamp it cannot write, and its own message.
    assert result.results[1].errors[0].code == "internal_error"
    assert result.results[1].errors[0].message == "the spine refused the stamp"
    assert not Entity.objects.filter(last_observed_batch_id=_id(9002)).exists()
    assert not _events(2)


def test_a_delete_lands_after_the_events_of_the_operations_before_it() -> None:
    assert _run([_create(1, "old")], batch=1).success
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(2, "a"), _create(3, "b"), _delete(1), _create(4, "c")], batch=2)
    assert result.success, result.errors
    assert _events(2) == [("create", _id(2)), ("create", _id(3)), ("delete", _id(1)), ("create", _id(4))]
    # Two buffered events flushed before the delete, the delete's own, then the last one.
    assert len(_event_inserts(captured)) == 3


def test_an_operation_on_a_target_with_a_buffered_write_flushes_first() -> None:
    with CaptureQueriesContext(connection) as captured:
        result = _run([_create(1, "a", kind="up"), _create(2, "b"), _patch(1, kind="down"), _create(3, "c")])
    assert result.success, result.errors
    assert _events() == [("create", _id(1)), ("create", _id(2)), ("update", _id(1)), ("create", _id(3))]
    assert len(_event_inserts(captured)) == 2


def test_a_type_with_a_save_receiver_sees_every_earlier_event_and_writes_its_own_at_once() -> None:
    seen: list[int] = []

    def reads_the_batch(sender: Any, instance: Any, **kwargs: Any) -> None:
        del sender, kwargs
        seen.append(BatchEvent.objects.filter(batch__entity_id=_id(9000)).count())

    post_save.connect(reads_the_batch, sender=PgNode, dispatch_uid="test.reads_the_batch")
    try:
        assert write_buffer.own_behaviour(PgNode) is not None
        assert write_buffer.own_behaviour(PgHub) is None
        with CaptureQueriesContext(connection) as captured:
            result = _run(
                [
                    _create(1, "h1", HUB),
                    _create(2, "h2", HUB),
                    _create(3, "n1"),
                    _create(4, "n2"),
                    _create(5, "h3", HUB),
                ]
            )
    finally:
        post_save.disconnect(sender=PgNode, dispatch_uid="test.reads_the_batch")
    assert result.success, result.errors
    # The receiver ran at each node's save: two hub events were already in the table for the
    # first node, and the first node's own event for the second.
    assert seen == [2, 3]
    # One flush of the two hubs, each node's own insert, and the last hub at the end.
    assert len(_event_inserts(captured)) == 4


def test_a_receiver_on_the_spine_row_or_the_history_row_counts_as_the_types_own() -> None:
    """A plain type's operation also saves its spine row and its history row: a receiver on either sees every earlier event."""
    from simple_history.signals import post_create_historical_record

    seen: list[int] = []

    def reads_the_batch(sender: Any, **kwargs: Any) -> None:
        del sender, kwargs
        seen.append(BatchEvent.objects.filter(batch__entity_id=_id(9000)).count())

    assert write_buffer.own_behaviour(PgHub) is None
    post_save.connect(reads_the_batch, sender=Entity, dispatch_uid="test.spine_reads")
    try:
        reason = write_buffer.own_behaviour(PgHub)
        assert reason is not None and reason.startswith("receiver:") and reason.endswith(".reads_the_batch")
        result = _run([_create(1, "h1", HUB), _create(2, "h2", HUB), _create(3, "h3", HUB)])
    finally:
        post_save.disconnect(sender=Entity, dispatch_uid="test.spine_reads")
    assert result.success, result.errors
    # At each spine save every earlier operation's event was already in the table, as with per_row.
    # (The first call is the batch's own spine row, minted before any operation.)
    assert seen == [0, 0, 1, 2]

    history = PgHub.history.model
    for signal in (post_save, post_create_historical_record):
        signal.connect(reads_the_batch, sender=history, dispatch_uid="test.history_reads")
        try:
            assert write_buffer.own_behaviour(PgHub) is not None, signal
            assert write_buffer.own_behaviour(PgNode) is None
        finally:
            signal.disconnect(sender=history, dispatch_uid="test.history_reads")
    assert write_buffer.own_behaviour(PgHub) is None


def test_an_accounted_for_receiver_is_exempt_only_where_it_belongs() -> None:
    from tap_grid.live_dimensions import invalidate_entity
    from tap_grid.spine_copies import fill_history_row

    assert write_buffer.own_behaviour(PgHub) is None
    assert write_buffer.event_receiver() is None
    # The history recorder is exempt as its own post_save handler on a model it tracks, nowhere else.
    tracked = [r for r in post_save._live_receivers(PgHub)[0] if hasattr(r, "__self__")]
    assert tracked, "PgHub has the history recorder on post_save"
    stock = tracked[0]
    post_save.connect(stock, sender=BatchEvent, dispatch_uid="test.recorder_on_events")
    try:
        assert write_buffer.event_receiver() is not None
    finally:
        post_save.disconnect(sender=BatchEvent, dispatch_uid="test.recorder_on_events")
    from django.db.models.signals import pre_save

    pre_save.connect(stock, sender=PgHub, dispatch_uid="test.recorder_on_pre_save")
    try:
        assert write_buffer.own_behaviour(PgHub) is not None
    finally:
        pre_save.disconnect(sender=PgHub, dispatch_uid="test.recorder_on_pre_save")
    # A recorder that is not TAP's own counts wherever it is, a tracked type included.
    from simple_history.models import HistoricalRecords

    foreign = HistoricalRecords()
    post_save.connect(foreign.post_save, sender=PgHub, weak=False, dispatch_uid="test.foreign_recorder")
    try:
        reason = write_buffer.own_behaviour(PgHub)
        assert reason is not None and reason.startswith("receiver:")
    finally:
        post_save.disconnect(sender=PgHub, dispatch_uid="test.foreign_recorder")
    # And TAP's own, on a model that is not a grid type.
    post_save.connect(stock, sender=Entity, dispatch_uid="test.recorder_on_spine")
    try:
        assert write_buffer.own_behaviour(PgHub) is not None
    finally:
        post_save.disconnect(sender=Entity, dispatch_uid="test.recorder_on_spine")
    for receiver, sender in ((invalidate_entity, PgHub), (fill_history_row, PgHub), (invalidate_entity, BatchEvent)):
        post_save.connect(receiver, sender=sender, dispatch_uid="test.misplaced")
        try:
            if sender is BatchEvent:
                assert write_buffer.event_receiver() is not None
            else:
                reason = write_buffer.own_behaviour(PgHub)
                assert reason is not None and reason.startswith("receiver:"), receiver.__name__
        finally:
            post_save.disconnect(sender=sender, dispatch_uid="test.misplaced")
    assert write_buffer.own_behaviour(PgHub) is None


def test_a_stamp_chunk_leaves_room_for_the_values_the_statement_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    from tap_grid import set_lookup

    assert _run([_create(i, f"n{i}") for i in range(5)], batch=1).success
    bound = write_buffer.STAMP_SET_PARAMETERS + 2
    monkeypatch.setattr(set_lookup, "MAX_BIND_PARAMETERS", bound)
    monkeypatch.setattr(write_buffer, "_events_per_statement", lambda: 5)
    with CaptureQueriesContext(connection) as captured:
        result = _run([_observe(i, f"n{i}", _window(9)) for i in range(5)], batch=2)
    assert result.success, result.errors
    stamps = _stamp_updates(captured)
    # Two ids a statement, so three statements, and none binds more values than the bound.
    assert len(stamps) == 3
    assert all(sql.count("::uuid") + sql.count("::timestamptz") <= bound for sql in stamps), stamps


def test_an_edge_with_a_receiver_reads_its_endpoints_as_stored_by_the_operations_before_it() -> None:
    """An endpoint observed earlier in the batch: the edge's receiver reads that observation's window."""
    assert _run([_create(1, "a"), _create(2, "b")], batch=1).success
    seen: list[Any] = []

    def reads_an_endpoint(sender: Any, instance: Any, **kwargs: Any) -> None:
        del sender, kwargs
        seen.append(instance.from_entity.collected_start)

    post_save.connect(reads_an_endpoint, sender=Edge, dispatch_uid="test.edge_reads_endpoint")
    try:
        result = _run([_observe(1, "a", _window(9)), _edge(3, 1, 2)], batch=2)
    finally:
        post_save.disconnect(sender=Edge, dispatch_uid="test.edge_reads_endpoint")
    assert result.success, result.errors
    assert seen == [_window(9).start]


def test_a_type_that_overrides_a_hook_is_never_buffered() -> None:
    # Dimension overrides two hooks, `save` and `validate`; the first in `HOOKS` order is the one named.
    assert write_buffer.own_behaviour(Dimension) == "hook:save"
    assert write_buffer.own_behaviour(Edge) is None

    class Plain(PgNode):
        class Meta:
            proxy = True
            app_label = "grid_fixtures"

    class Custom(PgNode):
        class Meta:
            proxy = True
            app_label = "grid_fixtures"

        def clean(self) -> None:
            super().clean()

    try:
        assert write_buffer.own_behaviour(Plain) is None
        assert write_buffer.own_behaviour(Custom) == "hook:clean"
    finally:
        from django.apps import apps

        for name in ("plain", "custom"):
            apps.all_models["grid_fixtures"].pop(name, None)
        apps.clear_cache()


def test_an_event_that_cannot_be_written_is_reported_on_its_own_operation_before_a_later_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first operation's event fails at the flush; the third operation fails validation."""
    _break_event_insert(monkeypatch, _id(1))
    result = _run([_create(1, "a"), _create(2, "b"), WriteOperation(verb="create_node", type_slug=NODE, payload={})])
    assert not result.success
    assert [(r.success, r.operation) for r in result.results] == [(False, "create_node")]
    assert result.results[0].errors[0].code == "evidence_not_recorded"
    assert not Entity.objects.filter(pk__in=[_id(1), _id(2)]).exists()
    assert not _events()


@pytest.mark.parametrize("later", ["a delete", "the same target", "a type with a receiver"])
def test_a_flush_that_fails_when_a_later_operation_forces_it_is_still_the_earlier_operations_failure(
    later: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flush happens inside the later operation's pipeline; the failure is not that operation's."""
    assert _run([_create(7, "old")], batch=1).success
    _break_event_insert(monkeypatch, _id(1))

    def nothing(sender: Any, **kwargs: Any) -> None:
        del sender, kwargs

    forcing = {
        "a delete": _delete(7),
        "the same target": _patch(1, kind="again"),
        "a type with a receiver": _create(3, "n", HUB),
    }[later]
    if later == "a type with a receiver":
        post_save.connect(nothing, sender=PgHub, dispatch_uid="test.nothing")
    try:
        result = _run([_create(1, "a"), _create(2, "b"), forcing, _create(4, "never")], batch=2)
    finally:
        post_save.disconnect(sender=PgHub, dispatch_uid="test.nothing")
    assert not result.success and not result.errors
    assert [(r.success, r.operation) for r in result.results] == [(False, "create_node")]
    assert result.results[0].errors[0].code == "evidence_not_recorded"
    assert not Entity.objects.filter(pk__in=[_id(1), _id(2), _id(3), _id(4)]).exists()
    assert Entity.objects.get(pk=_id(7)).deleted_at is None


def test_a_failure_of_the_bulk_statement_alone_writes_the_rows_singly_and_the_batch_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _break_event_insert(monkeypatch, None, bulk_only=True)
    with caplog.at_level(logging.WARNING, logger="tap_grid.write_buffer"):
        result = _run([_create(1, "a"), _create(2, "b"), _create(3, "c")])
    assert result.success, result.errors
    assert _events() == [("create", _id(1)), ("create", _id(2)), ("create", _id(3))]
    assert [r for r in caplog.records if "[7c1e]" in r.getMessage() and "written singly" in r.getMessage()]


def test_a_recovered_flush_does_not_rescue_an_operation_that_had_already_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _break_event_insert(monkeypatch, None, bulk_only=True)
    result = _run([_create(1, "a"), WriteOperation(verb="create_node", type_slug=NODE, payload={})])
    assert not result.success
    assert [r.success for r in result.results] == [True, False]
    assert result.results[1].errors[0].code == "validation_error"
    assert not Entity.objects.filter(pk=_id(1)).exists()


def test_a_dry_run_meets_the_failure_its_flush_would_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    clean = _run([_create(1, "a"), _create(2, "b")], dry_run=True)
    assert clean.success and clean.dry_run
    assert not _events() and not Entity.objects.filter(pk=_id(1)).exists()

    _break_event_insert(monkeypatch, _id(2))
    broken = _run([_create(1, "a"), _create(2, "b")], dry_run=True, batch=1)
    assert not broken.success
    assert [r.success for r in broken.results] == [True, False]
    assert broken.results[1].errors[0].code == "evidence_not_recorded"


def test_a_receiver_on_batch_events_keeps_the_batch_unbuffered_and_is_named() -> None:
    calls: list[str] = []

    def audit(sender: Any, instance: Any, **kwargs: Any) -> None:
        del sender, kwargs
        calls.append(str(instance.entity_id))

    post_save.connect(audit, sender=BatchEvent, dispatch_uid="test.audit_events")
    try:
        with CaptureQueriesContext(connection) as captured:
            result = _run([_create(1, "a"), _create(2, "b")])
    finally:
        post_save.disconnect(sender=BatchEvent, dispatch_uid="test.audit_events")
    assert result.success, result.errors
    assert result.engine == "per_operation"
    assert result.engine_reason.startswith("receiver:") and result.engine_reason.endswith(".audit")
    # No signal was missed: the receiver ran for each event, written at its own operation.
    assert calls == [_id(1), _id(2)]
    assert len(_event_inserts(captured)) == 2


def test_a_run_row_written_through_a_batch_still_meets_its_checks() -> None:
    """Run types keep a `pre_save` receiver, so their operations are never buffered or bulk-written."""
    from tap_cares.run_lifecycle import run_types

    for model in run_types():
        reason = write_buffer.own_behaviour(model)
        assert reason is not None and reason.startswith("receiver:tap_cares.runs."), model.__name__


def _recorded_engine(batch: int = 0) -> Any:
    from tap_grid.models import Batch

    return Batch.all_objects.get(entity_id=_id(9000 + batch)).metadata.get("write_engine")


def test_the_batch_row_records_the_engine_only_when_there_is_a_reason(settings: Any) -> None:
    assert _run([_create(1, "a")], batch=1).success
    assert _recorded_engine(1) is None

    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_PER_ROW
    assert _run([_create(2, "b")], batch=2).success
    assert _recorded_engine(2) == {"engine": "per_operation", "reason": "forced"}

    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_AUTO

    def audit(sender: Any, **kwargs: Any) -> None:
        del sender, kwargs

    post_save.connect(audit, sender=BatchEvent, dispatch_uid="test.audit_for_record")
    try:
        result = _run([_create(3, "c")], batch=3)
    finally:
        post_save.disconnect(sender=BatchEvent, dispatch_uid="test.audit_for_record")
    assert result.success, result.errors
    assert _recorded_engine(3) == {"engine": "per_operation", "reason": result.engine_reason}
    assert result.engine_reason.startswith("receiver:")


def test_recording_the_engine_keeps_what_the_batch_metadata_already_held(settings: Any) -> None:
    from tap_grid.batch import create_batch
    from tap_grid.models import Batch

    create_batch(entity_id=uuid.UUID(_id(9005)), name="held", source="test", description="d", metadata={"runs": 3})
    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_PER_ROW
    assert _run([_create(1, "a")], batch=5).success
    assert Batch.all_objects.get(entity_id=_id(9005)).metadata == {
        "runs": 3,
        "write_engine": {"engine": "per_operation", "reason": "forced"},
    }


def test_a_dry_run_records_nothing_on_the_batch_row(settings: Any) -> None:
    from tap_grid.models import Batch

    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_PER_ROW
    assert _run([_create(1, "a")], batch=6, dry_run=True).success
    assert not Batch.all_objects.filter(entity_id=_id(9006)).exists()


def test_the_set_engine_declines_every_batch_until_it_is_built(settings: Any) -> None:
    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_SET
    result = _run([_create(1, "a")])
    assert not result.success and not result.results
    assert (result.engine, result.errors[0].code) == ("set", "set_engine_declined")
    assert not Entity.objects.filter(pk=_id(1)).exists()
    # Declining leaves no caller context behind for the next write.
    settings.TAP_GRID_WRITE_ENGINE = write_buffer.ENGINE_AUTO
    assert create_node(NODE, {"name": "after"}, caller_context=_ctx(1)).success


def test_an_unknown_engine_is_refused_and_never_defaulted(settings: Any) -> None:
    settings.TAP_GRID_WRITE_ENGINE = "fast"
    with pytest.raises(ImproperlyConfigured, match="TAP_GRID_WRITE_ENGINE"):
        _run([_create(1, "a")])


# --- the differential: buffered equals per row ---------------------------------------------


def _dump() -> dict[str, Any]:
    """Every row the scenarios can touch, with generated ids and write-time timestamps left out."""
    events = list(
        BatchEvent.objects.order_by("timestamp", "id").values(
            "batch__entity_id",
            "event_type",
            "entity_id",
            "entity_type",
            "model_name",
            "actor_id",
            "metadata",
            "collected_start",
            "collected_end",
        )
    )
    spine = list(
        Entity.objects.order_by("pk").values(
            "pk",
            "entity_type",
            "name",
            "version",
            "last_changed_batch_id",
            "last_observed_batch_id",
            "collected_start",
            "collected_end",
        )
    )
    tombstoned = sorted(str(pk) for pk in Entity.objects.filter(deleted_at__isnull=False).values_list("pk", flat=True))
    typed: dict[str, Any] = {}
    for model in (PgNode, PgHub):
        fields = ("entity_id", "name", "kind", "severity_score", "flip_map")
        typed[model.__name__] = list(model.all_objects.order_by("entity_id").values(*fields))
        history = model.history.order_by("entity_id", "history_date", "history_id")
        typed[f"{model.__name__} history"] = list(history.values("entity_id", "name", "kind", "history_type"))
    edges = list(
        Edge.all_objects.order_by("entity_id").values(  # type: ignore[misc]  # the BaseModel manager's stub
            "entity_id", "from_entity_id", "to_entity_id", "edge_type"
        )
    )
    edge_history = list(
        Edge.history.order_by("entity_id", "history_date", "history_id").values("entity_id", "history_type")
    )
    return {
        "events": events,
        "spine": spine,
        "tombstoned": tombstoned,
        "typed": typed,
        "edges": edges,
        "edge history": edge_history,
    }


def _outcome(result: BatchWriteResult) -> dict[str, Any]:
    return {
        "success": result.success,
        "errors": [e.code for e in result.errors],
        "results": [
            (r.success, r.operation, str(r.entity_id), r.state, [e.code for e in r.errors], list(r.warnings))
            for r in result.results
        ],
    }


Scenario = Callable[[pytest.MonkeyPatch], list[BatchWriteResult]]


def _plain(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    del monkeypatch
    return [_run([_create(1, "a", kind="up"), _create(2, "b", HUB), _edge(3, 1, 2), _create(4, "c")])]


def _observed_then_changed(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """An unchanged observation followed by a changed patch of the same object."""
    del monkeypatch
    first = _run([_create(1, "a", kind="up"), _create(2, "b")], batch=1)
    second = _run([_patch(1, kind="up"), _create(5, "e"), _patch(1, kind="down"), _patch(2, name="b")], batch=2)
    return [first, second]


def _observations_in_two_windows(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """Unchanged observations under two collection windows, one object observed twice, one changed."""
    del monkeypatch
    first = _run([_create(i, f"n{i}") for i in range(5)], batch=1)
    second = _run(
        [
            _observe(0, "n0", _window(9)),
            _observe(1, "n1", _window(8)),
            _observe(2, "n2", _window(9)),
            _observe(0, "n0", _window(7)),
            _patch(3, kind="changed"),
            _observe(4, "n4"),
        ],
        batch=2,
    )
    return [first, second]


def _stamp_failure(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """The stamp of the second observation cannot be written; a later operation would fail validation."""
    import tap_grid.services as services

    pipeline = services._impl
    real = pipeline._write_observe_stamp

    def failing(entity_ids: list[Any], *args: Any) -> None:
        if uuid.UUID(_id(1)) in [uuid.UUID(str(e)) for e in entity_ids]:
            raise RuntimeError("the spine refused the stamp")
        real(entity_ids, *args)

    first = _run([_create(i, f"n{i}") for i in range(3)], batch=1)
    monkeypatch.setattr(pipeline, "_write_observe_stamp", failing)
    bad = WriteOperation(verb="create_node", type_slug=NODE, payload={}, entity_id=_id(8))
    return [first, _run([_observe(0, "n0"), _observe(1, "n1"), _observe(2, "n2"), bad], batch=2)]


def _history_failure_before_an_event_failure(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """An injected history-insert failure at an earlier operation than an injected event-insert failure."""
    _break_event_insert(monkeypatch, _id(3))
    _break_history_insert(monkeypatch, _id(2))
    return [_run([_create(1, "a"), _create(2, "b"), _create(3, "c"), _create(4, "d")])]


def _event_failure_before_a_history_failure(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """The other order: the event of an earlier operation fails, the history row of a later one would."""
    _break_event_insert(monkeypatch, _id(2))
    _break_history_insert(monkeypatch, _id(3))
    return [_run([_create(1, "a"), _create(2, "b"), _create(3, "c"), _create(4, "d")])]


def _one_object_written_three_times(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    del monkeypatch
    ops = [_create(1, "a", kind="first"), _create(2, "b"), _patch(1, kind="second"), _patch(1, kind="third", name="a3")]
    return [_run(ops)]


def _delete_between(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    del monkeypatch
    first = _run([_create(1, "old"), _create(2, "kept")], batch=1)
    second = _run([_create(3, "a"), _delete(1), _create(4, "b"), _edge(5, 3, 2)], batch=2)
    return [first, second]


def _validation_failure(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    del monkeypatch
    bad = WriteOperation(verb="create_node", type_slug=NODE, payload={}, entity_id=_id(3))
    return [_run([_create(1, "a"), _create(2, "b"), bad, _create(4, "never")])]


def _event_failure_before_a_validation_failure(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """An injected event-insert failure at an earlier operation than a validation failure."""
    _break_event_insert(monkeypatch, _id(2))
    bad = WriteOperation(verb="create_node", type_slug=NODE, payload={}, entity_id=_id(4))
    return [_run([_create(1, "a"), _create(2, "b"), _create(3, "c"), bad])]


def _event_failure_met_at_a_delete(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """The failing event belongs to the first operation; a later delete is what forces the flush."""
    first = _run([_create(7, "old")], batch=1)
    _break_event_insert(monkeypatch, _id(1))
    return [first, _run([_create(1, "a"), _create(2, "b"), _delete(7), _create(4, "never")], batch=2)]


def _receiver_reads_history(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    """A typed model's `post_save` receiver reads an earlier operation's history and its own row's."""
    del monkeypatch
    read: list[tuple[int, int]] = []

    def reads(sender: Any, instance: Any, **kwargs: Any) -> None:
        del sender, kwargs
        earlier = PgHub.history.count()
        own = PgNode.history.filter(entity_id=instance.entity_id).count()
        read.append((earlier, own))
        # What it read becomes part of the grid, so a difference between the engines is a difference in rows.
        PgNode.all_objects.filter(pk=instance.pk).update(  # type: ignore[misc]  # the BaseModel manager's stub
            severity_score=earlier * 10 + own
        )

    # Connected after the history recorder, so it sees its own operation's history row.
    post_save.connect(reads, sender=PgNode, dispatch_uid="test.reads_history")
    try:
        return [
            _run(
                [
                    _create(1, "h1", HUB),
                    _create(2, "h2", HUB),
                    _create(3, "n1"),
                    _create(4, "h3", HUB),
                    _create(5, "n2"),
                ]
            )
        ]
    finally:
        post_save.disconnect(sender=PgNode, dispatch_uid="test.reads_history")


def _dry_run(monkeypatch: pytest.MonkeyPatch) -> list[BatchWriteResult]:
    del monkeypatch
    return [_run([_create(1, "a"), _create(2, "b"), _edge(3, 1, 2)], dry_run=True)]


SCENARIOS: dict[str, Scenario] = {
    "plain creates and an edge": _plain,
    "an unchanged observation, then a changed patch of the same object": _observed_then_changed,
    "unchanged observations in two windows, one object twice": _observations_in_two_windows,
    "a stamp cannot be written, before a validation failure": _stamp_failure,
    "a history insert fails at an earlier operation than an event insert": _history_failure_before_an_event_failure,
    "an event insert fails at an earlier operation than a history insert": _event_failure_before_a_history_failure,
    "one object written three times": _one_object_written_three_times,
    "a delete between creates": _delete_between,
    "a validation failure in the middle": _validation_failure,
    "an event insert fails at an earlier operation than a validation failure": _event_failure_before_a_validation_failure,
    "an event insert fails and a later delete forces the flush": _event_failure_met_at_a_delete,
    "a receiver reads an earlier operation's history and its own": _receiver_reads_history,
    "a dry run": _dry_run,
}


def _under(engine: str, scenario: Scenario, settings: Any) -> Iterator[tuple[list[dict[str, Any]], dict[str, Any]]]:
    """Run the scenario under `engine` from the current grid, yield what it left, and undo it."""
    settings.TAP_GRID_WRITE_ENGINE = engine
    with pytest.MonkeyPatch.context() as patch:
        savepoint = transaction.savepoint()
        try:
            outcomes = [_outcome(result) for result in scenario(patch)]
            yield outcomes, _dump()
        finally:
            transaction.savepoint_rollback(savepoint)


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_buffered_and_per_row_leave_the_same_results_and_rows(name: str, settings: Any) -> None:
    scenario = SCENARIOS[name]
    (reference,) = list(_under(write_buffer.ENGINE_PER_ROW, scenario, settings))
    (buffered,) = list(_under(write_buffer.ENGINE_PER_OPERATION, scenario, settings))
    assert buffered[0] == reference[0]
    for table in reference[1]:
        assert buffered[1][table] == reference[1][table], table
    # The comparison is not vacuous: the reference run wrote something, or was a dry run or a failure.
    assert reference[1]["events"] or not all(o["success"] for o in reference[0]) or name == "a dry run"
