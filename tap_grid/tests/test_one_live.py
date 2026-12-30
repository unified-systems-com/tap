"""At most one live edge per source (required from 0.10), tap_grid/specs/spec-grid-edge.md.

The count runs in the batch consistency phase, inside the transaction, after the claim. These tests
drive it through ``write_batch``, the same path GRIFT and the verbs use.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from tap_auth.actors import COLLECTOR, get_builtin_actor
from tap_grid.batch_consistency import registered_batch_checks
from tap_grid.caller_context import CallerContext
from tap_grid.constraints import (
    _ONE_LIVE_PER_SOURCE,
    is_one_live_per_source,
    register_edge_one_live_per_source,
    true_one_live_types,
)
from tap_grid.models import Edge, Entity
from tap_grid.one_live import CHECK_NAME, VIOLATION_CODE
from tap_grid.service_types import WriteOperation
from tap_grid.services import create_node, write_batch

pytestmark = pytest.mark.django_db

TYPE = "ONE_LIVE_TEST"

DECLARED = pytest.mark.spec("req-grid-edge-one-live-per-source-1")
REFUSED = pytest.mark.spec("req-grid-edge-one-live-per-source-2")
MOVE = pytest.mark.spec("req-grid-edge-one-live-per-source-4")
TOMBSTONE = pytest.mark.spec("req-grid-edge-one-live-per-source-5")
TYPE_CHANGE = pytest.mark.spec("req-grid-edge-one-live-per-source-6")
ENDPOINTS = pytest.mark.spec("req-grid-edge-one-live-per-source-4")


@pytest.fixture
def registry() -> Iterator[None]:
    """Declare TYPE true for the test and restore the registry afterwards."""
    before_true = dict(_ONE_LIVE_PER_SOURCE)
    register_edge_one_live_per_source(TYPE, True)
    yield
    _ONE_LIVE_PER_SOURCE.clear()
    _ONE_LIVE_PER_SOURCE.update(before_true)


def _program() -> CallerContext:
    return CallerContext(user=get_builtin_actor(COLLECTOR))


def _node(name: str) -> Entity:
    made = create_node("grid_fixtures__node", {"name": name, "description": ""}, caller_context=_program())
    assert made.success, made.errors
    assert made.entity_id is not None
    return Entity.objects.get(pk=made.entity_id)


def _create(source: Entity, target: Entity, edge_type: str = TYPE) -> WriteOperation:
    return WriteOperation(
        verb="create_edge",
        from_target=str(source.id),
        to_target=str(target.id),
        edge_type=edge_type,
        payload={"properties": {}},
    )


def _write(ops: list[WriteOperation], name: str = "one-live") -> Any:
    return write_batch(ops, caller_context=_program(), batch_name=name, batch_description=f"{name} test")


def _codes(result: Any) -> list[str]:
    """Each error's code and detail: a batch consistency failure carries its own code as the detail."""
    errors = [e for r in result.results for e in r.errors]
    return [str(e.code) for e in errors] + [str(e.detail) for e in errors if getattr(e, "detail", None)] + [
        str(e.field) for e in errors if getattr(e, "field", None)
    ]


def _live_count(source: Entity, edge_type: str = TYPE) -> int:
    return Edge.objects.filter(from_entity=source, edge_type=edge_type, spine_deleted_at__isnull=True).count()


@DECLARED
class TestDeclaration:
    def test_the_check_is_registered_at_ready(self) -> None:
        assert CHECK_NAME in registered_batch_checks()

    def test_true_is_read_and_false_is_not(self) -> None:
        register_edge_one_live_per_source("ONE_LIVE_TRUE_X", True)
        register_edge_one_live_per_source("ONE_LIVE_FALSE_X", False)
        try:
            assert is_one_live_per_source("ONE_LIVE_TRUE_X")
            assert not is_one_live_per_source("ONE_LIVE_FALSE_X")
            assert "ONE_LIVE_TRUE_X" in true_one_live_types()
            assert "ONE_LIVE_FALSE_X" not in true_one_live_types()
        finally:
            for t in ("ONE_LIVE_TRUE_X", "ONE_LIVE_FALSE_X"):
                _ONE_LIVE_PER_SOURCE.pop(t, None)

    @pytest.mark.spec("req-grid-edge-one-live-per-source-1")
    @pytest.mark.parametrize("value", [None, "false", 0, 1])
    def test_an_absent_or_non_boolean_declaration_is_refused(self, value: object) -> None:
        """Required from 0.10: no undeclared state, and no coercion of a non-boolean value."""
        from django.core.exceptions import ImproperlyConfigured

        bad: Any = value
        with pytest.raises(ImproperlyConfigured, match="must declare at_most_one_live_per_source"):
            register_edge_one_live_per_source("ONE_LIVE_NOKEY_X", bad)
        assert "ONE_LIVE_NOKEY_X" not in _ONE_LIVE_PER_SOURCE


@DECLARED
@REFUSED
def test_a_second_live_pointer_from_one_source_is_refused(registry: None) -> None:
    source, first, second = _node("s"), _node("a"), _node("b")
    assert _write([_create(source, first)]).success
    result = _write([_create(source, second)], name="second")
    assert not result.success
    assert any(VIOLATION_CODE in code for code in _codes(result)), _codes(result)
    assert _live_count(source) == 1


@MOVE
def test_a_move_retires_and_creates_in_one_batch(registry: None) -> None:
    source, first, second = _node("s"), _node("a"), _node("b")
    assert _write([_create(source, first)]).success
    old = Edge.objects.get(from_entity=source, edge_type=TYPE, spine_deleted_at__isnull=True)
    retire = WriteOperation(verb="delete_edge", target=str(old.entity_id), payload={}, reason="operator")
    result = _write([retire, _create(source, second)], name="move")
    assert result.success, _codes(result)
    assert _live_count(source) == 1


@TOMBSTONE
def test_a_tombstoned_edge_does_not_occupy_the_slot(registry: None) -> None:
    source, first, second = _node("s"), _node("a"), _node("b")
    assert _write([_create(source, first)]).success
    old = Edge.objects.get(from_entity=source, edge_type=TYPE, spine_deleted_at__isnull=True)
    assert _write([WriteOperation(verb="delete_edge", target=str(old.entity_id), payload={}, reason="operator")], name="retire").success
    assert _write([_create(source, second)], name="again").success
    assert _live_count(source) == 1


def test_a_false_declared_type_is_not_counted() -> None:
    source, first, second = _node("s"), _node("a"), _node("b")
    register_edge_one_live_per_source("ONE_LIVE_FALSE_T", False)
    try:
        assert _write([_create(source, first, "ONE_LIVE_FALSE_T")]).success
        assert _write([_create(source, second, "ONE_LIVE_FALSE_T")], name="again").success
        assert _live_count(source, "ONE_LIVE_FALSE_T") == 2
    finally:
        _ONE_LIVE_PER_SOURCE.pop("ONE_LIVE_FALSE_T", None)


@ENDPOINTS
def test_an_endpoint_key_on_patch_is_refused(registry: None) -> None:
    """Endpoints do not change (spec 'Endpoints do not change'): a patch naming one writes nothing."""
    source, other, target = _node("s"), _node("o"), _node("t")
    assert _write([_create(source, target)]).success
    edge = Edge.objects.get(from_entity=source, edge_type=TYPE, spine_deleted_at__isnull=True)
    op = WriteOperation(
        verb="patch_edge",
        target=str(edge.entity_id),
        payload={"properties": {}, "from_entity": str(other.id)},
    )
    result = _write([op], name="endpoint")
    assert not result.success
    assert "validation_error" in _codes(result), _codes(result)
    edge.refresh_from_db()
    assert edge.from_entity_id == source.pk


@TYPE_CHANGE
def test_an_edge_type_change_is_refused_today(registry: None) -> None:
    """`_impl.py:1066-1068` refuses an edge_type change; the count is not the guard for it."""
    source, target = _node("s"), _node("t")
    assert _write([_create(source, target)]).success
    edge = Edge.objects.get(from_entity=source, edge_type=TYPE, spine_deleted_at__isnull=True)
    op = WriteOperation(verb="patch_edge", target=str(edge.entity_id), payload={"properties": {}, "edge_type": "OTHER"})
    result = _write([op], name="type")
    assert not result.success
    edge.refresh_from_db()
    assert edge.edge_type == TYPE


def test_the_uuid_helper_is_stable() -> None:
    from tap_grid.one_live import one_live_key

    u = uuid.UUID("12345678-1234-5678-1234-567812345678")
    assert one_live_key("T", u) == f"one-live:T:{u}"


@pytest.mark.spec("req-grid-edge-one-live-per-source-7")
def test_boot_report_logs_existing_duplicates_and_never_refuses(caplog: pytest.LogCaptureFixture) -> None:
    """Read-only boot report (req-grid-edge-one-live-per-source-7): a duplicate that already exists is
    logged with its source and count; the report returns and nothing is refused or changed.

    The duplicate is written while the type is declared false, which is how a process on an older
    registry produces one; the registry is then flipped to true, as boot would read it."""
    import logging

    from tap_grid.one_live import report_one_live_at_boot

    dup_type = "ONE_LIVE_DUP_T"
    source, first, second = _node("s"), _node("a"), _node("b")
    register_edge_one_live_per_source(dup_type, False)
    try:
        assert _write([_create(source, first, dup_type)]).success
        assert _write([_create(source, second, dup_type)], name="dup").success
        _ONE_LIVE_PER_SOURCE.pop(dup_type, None)
        register_edge_one_live_per_source(dup_type, True)
        with caplog.at_level(logging.WARNING, logger="tap_grid.one_live"):
            report = report_one_live_at_boot()
        from tap_grid.models import Edge

        ours = [d for d in report["duplicates"] if d["edge_type"] == dup_type]
        assert len(ours) == 1, ours  # one entry per duplicate, not two
        assert (ours[0]["source"], ours[0]["count"]) == (str(source.id), 2)
        ids = {
            str(pk)
            for pk in Edge.objects.filter(
                edge_type=dup_type, from_entity_id=source.id, spine_deleted_at__isnull=True
            ).values_list("pk", flat=True)
        }
        assert len(ids) == 2 and set(ours[0]["edges"]) == ids  # the report names both edges
        warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and dup_type in r.getMessage()]
        assert len(warned) == 1, warned  # one warning per duplicate
        assert f"source {source.id} holds 2 live {dup_type} edges" in warned[0]
        assert all(pk in warned[0] for pk in ids)
        assert _live_count(source, dup_type) == 2  # nothing retired or refused
    finally:
        _ONE_LIVE_PER_SOURCE.pop(dup_type, None)


@pytest.mark.spec("req-grid-edge-one-live-per-source-7")
def test_boot_report_groups_through_default_ordering(caplog: pytest.LogCaptureFixture) -> None:
    """Edge carries Meta.ordering (-entity__created_at). Without order_by() that ordering joins the
    GROUP BY and splits each group, so no count reaches two and the duplicate is silently missed.
    The two edges here have different entity creation times, which is what splits the group."""
    import logging

    from tap_grid.one_live import report_one_live_at_boot

    dup_type = "ONE_LIVE_ORDER_T"
    source, first, second = _node("s"), _node("a"), _node("b")
    register_edge_one_live_per_source(dup_type, False)
    try:
        assert _write([_create(source, first, dup_type)]).success
        assert _write([_create(source, second, dup_type)], name="dup").success
        _ONE_LIVE_PER_SOURCE.pop(dup_type, None)
        register_edge_one_live_per_source(dup_type, True)
        with caplog.at_level(logging.WARNING, logger="tap_grid.one_live"):
            report = report_one_live_at_boot()
        found = [d for d in report["duplicates"] if d["edge_type"] == dup_type]
        assert len(found) == 1 and (found[0]["source"], found[0]["count"]) == (str(source.id), 2)
    finally:
        _ONE_LIVE_PER_SOURCE.pop(dup_type, None)


@pytest.mark.spec("req-grid-edge-one-live-per-source-7")
def test_boot_continues_when_the_report_cannot_read(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The boot call site (tap_boot/orchestrator.py, _report_one_live_per_source) is a diagnostic: a
    failing read is logged and the call returns, so the next boot phase still runs."""
    import logging

    from django.db.models.query import QuerySet

    from tap_boot.orchestrator import _report_one_live_per_source

    register_edge_one_live_per_source("ONE_LIVE_FAIL_T", True)

    def _refused(self: QuerySet[Any], *args: Any, **kwargs: Any) -> Any:
        raise PermissionError("read refused by the guard")

    try:
        monkeypatch.setattr(QuerySet, "annotate", _refused)
        with caplog.at_level(logging.WARNING, logger="tap_grid.one_live"):
            _report_one_live_per_source()  # must return, not raise
        assert "[9c41] one-live-per-source: the boot report could not read live edges; boot continues" in caplog.text
    finally:
        _ONE_LIVE_PER_SOURCE.pop("ONE_LIVE_FAIL_T", None)
