"""Many subjects' timelines (``req-grid-history-timelines``, spec-grid-history.md).

The many-subject form of ``timeline()``, built to the many-subject read convention
(``req-grid-service-read-many``, spec-grid-service-read.md). Rows use the neutral grid_fixtures
``PgNode`` and ``PgLeaf`` and the unconstrained ``PG_LINKS`` edge. ``timelines()`` reads on the
``search_readonly`` connection, so these tests commit their writes (``transaction=True``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connection, connections
from django.test.utils import CaptureQueriesContext
from tap_plugin.grid_fixtures.models.pg_leaf import PgLeaf
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap.db_aliases import SEARCH_READONLY
from tap_auth import capabilities as caps
from tap_grid import history
from tap_grid.grid_tables import history_tables
from tap_grid.history import HistoryEntry, HistoryNotTracked, Timeline, Timelines, timeline, timelines
from tap_grid.models import Edge, Entity
from tap_grid.services import create_edge, create_node, delete_node, purge_node
from tap_grid.tests.test_history_scope import UNTRACKED_TYPE, untracked_model  # noqa: F401 - a fixture, used by name
from tap_grid.tests.test_history_timeline import BOTH_DBS, LINK, _create, _ctx, _patch, as_actor  # noqa: F401

LEAF = PgLeaf.ENTITY_TYPE

pytestmark = pytest.mark.django_db(transaction=True, databases=BOTH_DBS)


def _leaf(name: str) -> uuid.UUID:
    made = create_node(LEAF, {"name": name}, caller_context=_ctx())
    assert made.success, made.errors
    return uuid.UUID(str(made.entity_id))


def _edge(a: uuid.UUID, b: uuid.UUID) -> Edge:
    return create_edge(Entity.objects.get(pk=a), Entity.objects.get(pk=b), LINK, {"w": 1})


def _history_reads(captured: CaptureQueriesContext) -> list[str]:
    return [q["sql"] for q in captured.captured_queries if any(f'"{t}"' in q["sql"] for t in history_tables())]


def _spine_reads(captured: CaptureQueriesContext) -> list[str]:
    spine = f'FROM "{Entity._meta.db_table}"'
    return [
        q["sql"] for q in captured.captured_queries if spine in q["sql"] and q["sql"] not in _history_reads(captured)
    ]


@pytest.fixture
def untracked_row(untracked_model: Any) -> Any:  # noqa: F811
    """One committed node of a type that keeps no history; its table is dropped afterwards."""
    with connection.schema_editor() as editor:
        editor.create_model(untracked_model)
    try:
        made = create_node(UNTRACKED_TYPE, {"name": "untracked"})
        assert made.success, made.errors
        yield untracked_model.all_objects.get(entity_id=made.entity_id)
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(untracked_model)


@pytest.mark.spec("req-grid-history-timelines-1")
@pytest.mark.spec("req-grid-service-read-many-1")
def test_each_timeline_equals_the_one_read_alone() -> None:
    changed = _create("changed", severity_score=1)
    _patch(changed, description="two")
    _patch(changed, severity_score=3)
    retired = _create("retired")
    assert delete_node(retired, caller_context=_ctx()).success
    plain, leaf = _create("plain"), _leaf("leaf")
    edge = _edge(changed, plain)
    subjects = [changed, str(retired), PgNode.objects.get(entity_id=plain), leaf, edge]

    answer = timelines(subjects)
    assert list(answer.timelines) == [str(changed), str(retired), str(plain), str(leaf), str(edge.entity_id)]
    assert (answer.missing, answer.untracked, answer.incomplete) == ([], [], [])
    for subject in subjects:
        assert answer.timeline(subject) == timeline(subject)

    nodes = [changed, retired, plain]
    filtered = timelines(nodes, fields=["severity_score"])
    for node in nodes:
        assert filtered.timelines[str(node)] == timeline(node, fields=["severity_score"])
    assert [e.version for e in filtered.timelines[str(changed)].entries] == [1, 3]


@pytest.mark.spec("req-grid-history-timelines-2")
@pytest.mark.spec("req-grid-history-timelines-3")
def test_every_subject_is_answered_once_in_one_of_three(settings: Any, untracked_row: Any) -> None:
    first, second = _create("first"), _create("second")
    unknown = uuid.uuid4()
    purged = _create("purged")
    kept = PgNode.objects.get(entity_id=purged)
    settings.DEBUG = True  # purge is a development verb (req-grid-service-purge)
    assert purge_node(purged, reason="test_purge").success
    untracked_id = str(untracked_row.entity_id)

    answer = timelines([second, unknown, untracked_id, first, kept, second, str(first)])
    assert list(answer.timelines) == [str(second), str(first)]
    assert answer.missing == [str(unknown), str(purged)]
    assert answer.untracked == [untracked_id]

    assert answer.timeline(first) == timeline(first)
    with pytest.raises(LookupError, match=str(unknown)):
        answer.timeline(unknown)
    with pytest.raises(HistoryNotTracked):
        answer.timeline(untracked_id)
    with pytest.raises(KeyError):
        answer.timeline(uuid.uuid4())


@pytest.mark.spec("req-grid-history-timelines-2")
def test_a_kept_untracked_instance_is_untracked_and_reads_nothing(settings: Any, untracked_row: Any) -> None:
    settings.DEBUG = True
    assert purge_node(untracked_row.entity_id, reason="test_purge").success
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        answer = timelines([untracked_row])
    assert answer.untracked == [str(untracked_row.entity_id)]
    assert (answer.timelines, answer.missing) == ({}, [])
    assert not captured.captured_queries
    with pytest.raises(HistoryNotTracked):
        answer.timeline(untracked_row)
    # Named as both its kept instance and its id, it is one subject and the instance's type wins.
    gone = str(untracked_row.entity_id)
    for both in ([untracked_row, gone], [gone, untracked_row]):
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            again = timelines(both)
        assert (again.untracked, again.missing, again.timelines) == ([gone], [], {})
        assert not captured.captured_queries


@pytest.mark.spec("req-grid-history-timelines-5")
def test_an_untracked_subject_takes_no_part_in_the_fields_check(untracked_row: Any) -> None:
    node = _create("tracked", severity_score=1)
    answer = timelines([node, untracked_row], fields=["severity_score"])
    assert list(answer.timelines) == [str(node)]
    assert answer.untracked == [str(untracked_row.entity_id)]


@pytest.mark.spec("req-grid-history-timelines-4")
def test_authorized_once_and_first(as_actor: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    ids = [_create(f"guarded-{n}") for n in range(3)]
    as_actor("reader", caps.READ_CAPABILITY)
    with (
        CaptureQueriesContext(connections[SEARCH_READONLY]) as captured,
        pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY),
    ):
        timelines(ids)
    assert not captured.captured_queries

    as_actor("historian", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
    calls: list[int] = []
    authorize = history._authorize_history_read

    def counted() -> None:
        calls.append(1)
        authorize()

    monkeypatch.setattr(history, "_authorize_history_read", counted)
    assert len(timelines(ids).timelines) == 3
    assert calls == [1]


@pytest.mark.spec("req-grid-history-timelines-5")
def test_a_problem_with_the_call_raises_and_reads_no_history() -> None:
    node, other = _create("node"), _create("other")
    edge = _edge(node, other)
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        with pytest.raises(ValueError, match="collection"):
            timelines(node)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="collection"):
            timelines(str(node))
        with pytest.raises(ValueError, match="not a subject"):
            timelines([node, "not-an-id"])
        with pytest.raises(ValueError, match="not a subject"):
            timelines([node, 7])
        with pytest.raises(ValueError, match="edge: severity_score"):
            timelines([node, edge.entity_id], fields=["severity_score"])
    assert not _history_reads(captured)


@pytest.mark.spec("req-grid-history-timelines-5")
def test_the_fields_check_comes_before_a_subject_is_found_missing(settings: Any) -> None:
    live, a, b = _create("live"), _create("a"), _create("b")
    kept = _edge(a, b)
    settings.DEBUG = True  # purge is a development verb (req-grid-service-purge)
    assert purge_node(a, reason="test_purge").success
    assert not Entity.objects.filter(pk=kept.entity_id).exists()
    with (
        CaptureQueriesContext(connections[SEARCH_READONLY]) as captured,
        pytest.raises(ValueError, match="edge: severity_score"),
    ):
        timelines([live, kept], fields=["severity_score"])
    assert not _history_reads(captured)
    assert timelines([live, kept]).missing == [str(kept.entity_id)]


@pytest.mark.spec("req-grid-history-timelines-6")
def test_statements_follow_history_tables_not_subjects(monkeypatch: pytest.MonkeyPatch) -> None:
    nodes = [_create(f"n{n}") for n in range(50)]
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert len(timelines(nodes).timelines) == 50
    assert (len(_spine_reads(captured)), len(_history_reads(captured))) == (1, 1)

    leaves = [_leaf(f"l{n}") for n in range(50)]
    edges = [_edge(nodes[n], nodes[n + 1]) for n in range(10)]
    everything: list[Any] = [*nodes, *leaves, *[e.entity_id for e in edges]]
    reader = history._read_history
    asked: dict[type, list[int]] = {}

    def spy(model_cls: type, entity_ids: list[str], own: list[Any]) -> Any:
        asked.setdefault(model_cls, []).append(len(entity_ids))
        return reader(model_cls, entity_ids, own)

    monkeypatch.setattr(history, "_read_history", spy)
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert len(timelines(everything).timelines) == 110
    assert (len(_spine_reads(captured)), len(_history_reads(captured))) == (1, 3)
    # The spine statement binds its ids as one array, never one parameter each.
    [spine] = _spine_reads(captured)
    assert "= ANY(" in spine and " IN (" not in spine
    # Each table's subjects go to the reader once, whole: one array, never split.
    assert asked == {PgNode: [50], PgLeaf: [50], Edge: [10]}

    instances: list[Any] = [
        *PgNode.objects.filter(entity_id__in=nodes),
        *PgLeaf.objects.filter(entity_id__in=leaves),
        *edges,
    ]
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert len(timelines(instances).timelines) == 110
    assert (len(_spine_reads(captured)), len(_history_reads(captured))) == (0, 3)


@pytest.mark.spec("req-grid-history-timelines-7")
def test_an_empty_call_reads_nothing_and_is_still_authorized(as_actor: Any) -> None:  # noqa: F811
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert timelines([]) == Timelines()
    assert not captured.captured_queries
    as_actor("reader", caps.READ_CAPABILITY)
    with pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY):
        timelines([])


@pytest.mark.spec("req-grid-history-timelines-8")
def test_an_incomplete_history_is_stated_for_its_subject_only() -> None:
    whole, gappy = _create("whole"), _create("gappy")
    _patch(gappy, description="two")
    _patch(gappy, description="three")
    middle = PgNode.history.filter(entity_id=gappy).order_by("history_id")[1]
    PgNode.history.filter(history_id=middle.history_id).delete()
    answer = timelines([whole, gappy])
    assert answer.timelines[str(whole)].complete is True
    broken = answer.timelines[str(gappy)]
    assert (broken.complete, broken.recorded_versions, broken.expected_versions) == (False, 2, 3)
    assert answer.incomplete == [str(gappy)]


@pytest.mark.spec("req-grid-history-timelines-9")
def test_both_forms_read_through_one_reader_and_one_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    node = _create("shared")
    reader = history._read_history
    seen: list[list[str]] = []

    def spy(model_cls: type, entity_ids: list[str], own: list[Any]) -> Any:
        seen.append(list(entity_ids))
        return reader(model_cls, entity_ids, own)

    builder = history._build_timeline
    built: list[str] = []

    def build_spy(entity_id: str, *args: Any) -> Timeline:
        built.append(entity_id)
        return builder(entity_id, *args)

    monkeypatch.setattr(history, "_read_history", spy)
    monkeypatch.setattr(history, "_build_timeline", build_spy)
    assert timeline(node) == timelines([node]).timelines[str(node)]
    assert seen == [[str(node)], [str(node)]]
    assert built == [str(node), str(node)]


@pytest.mark.spec("req-grid-history-timelines-10")
def test_no_backend_objects_escape() -> None:
    node = _create("plain", tags={"k": [1, 2]})
    answer = timelines([node, uuid.uuid4()])
    assert isinstance(answer, Timelines)
    assert all(isinstance(k, str) and isinstance(v, Timeline) for k, v in answer.timelines.items())
    assert all(isinstance(i, str) for i in [*answer.missing, *answer.untracked, *answer.incomplete])

    def plain(value: Any) -> bool:
        if isinstance(value, dict):
            return all(isinstance(k, str) and plain(v) for k, v in value.items())
        if isinstance(value, list):
            return all(plain(v) for v in value)
        return isinstance(value, (str, int, float, bool, type(None), dt.datetime))

    for found in answer.timelines.values():
        assert all(isinstance(e, HistoryEntry) for e in found.entries)
        assert all(plain(row) for row in found.rows())
