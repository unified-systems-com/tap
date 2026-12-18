"""History reads bounded in time (``req-grid-history-query``, spec-grid-history.md).

The bounds are keyword arguments of ``timeline()`` and ``timelines()``: ``as_of`` and
``recorded_after`` on transaction time, ``event_window`` on event time, and the ``actors`` and
``batch_ids`` filters. Rows use the neutral grid_fixtures ``PgNode`` and ``PgLeaf`` and the
unconstrained ``PG_LINKS`` edge. The reads run on ``search_readonly``, so these tests commit their
writes (``transaction=True``).
"""

from __future__ import annotations

import datetime as dt
import uuid
import zoneinfo
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap.db_aliases import SEARCH_READONLY
from tap_auth import capabilities as caps
from tap_grid.caller_context import CallerContext
from tap_grid.event_time import Moment, overlaps
from tap_grid.history import CHANGE_RETIRED, HistoryService, Timeline, set_history_user, timeline, timelines
from tap_grid.models import Edge, Entity
from tap_grid.services import create_edge, create_node, delete_edge_by_entity, delete_node, patch_node
from tap_grid.tests.test_history_timeline import BOTH_DBS, LINK, _create, _ctx, _patch, as_actor  # noqa: F401
from tap_grid.tests.test_history_timelines import _leaf

pytestmark = pytest.mark.django_db(transaction=True, databases=BOTH_DBS)


@pytest.fixture
def moment_on_observed_at(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PgNode`` declares ``observed_at`` as its event time for the test."""
    monkeypatch.setattr(PgNode, "EVENT_TIME", Moment("observed_at", "occurred"), raising=False)


def _edge(a: uuid.UUID, b: uuid.UUID) -> Edge:
    return create_edge(Entity.objects.get(pk=a), Entity.objects.get(pk=b), LINK, {"w": 1})


def _five_versions() -> tuple[uuid.UUID, list[dt.datetime]]:
    """A node created and changed four times; its versions' ``recorded_at``, oldest first."""
    node = _create("dial", severity_score=1)
    _patch(node, description="two")
    _patch(node, severity_score=3)
    _patch(node, description="four")
    _patch(node, severity_score=5)
    return node, [e.recorded_at for e in timeline(node).entries]


def _filtered(whole: Timeline, keep: Any) -> list[Any]:
    return [e for e in whole.entries if keep(e)]


@pytest.mark.spec("req-grid-history-query-1")
def test_a_window_keeps_what_was_recorded_after_its_start_and_by_its_end() -> None:
    node, at = _five_versions()
    window = timeline(node, recorded_after=at[0], as_of=at[2])
    assert [e.version for e in window.entries] == [2, 3]
    assert [e.version for e in timeline(node, recorded_after=at[2]).entries] == [4, 5]
    # Consecutive windows share no version and miss none.
    later = timeline(node, recorded_after=at[2], as_of=at[4])
    assert [e.version for e in window.entries + later.entries] == [2, 3, 4, 5]


@pytest.mark.spec("req-grid-history-query-2")
def test_as_of_keeps_what_was_recorded_by_then_and_its_last_is_the_version_in_force() -> None:
    node, at = _five_versions()
    whole = timeline(node)
    cut = timeline(node, as_of=at[2])
    assert cut.entries == whole.entries[:3]  # the entry recorded exactly at as_of is kept
    assert cut.first == whole.entries[0]
    assert cut.last is not None and cut.last.values["severity_score"] == 3
    assert cut.last.values["description"] == "two"
    assert cut.present
    between = at[2] + (at[3] - at[2]) / 2
    assert timeline(node, as_of=between).entries == whole.entries[:3]


@pytest.mark.spec("req-grid-history-query-3")
def test_the_bounds_compose_and_change_nothing_in_the_entries_they_keep(moment_on_observed_at: None) -> None:
    node = _create("composed", observed_at="2026-01-10T00:00:00Z")
    _patch(node, description="b")
    _patch(node, observed_at="2026-03-10T00:00:00Z")
    _patch(node, severity_score=7)
    _patch(node, observed_at="2026-05-10T00:00:00Z")
    whole = timeline(node)
    at = [e.recorded_at for e in whole.entries]
    window = (dt.datetime(2026, 3, 1, tzinfo=dt.UTC), dt.datetime(2026, 4, 1, tzinfo=dt.UTC))

    found = timeline(node, as_of=at[3], event_window=window)
    assert found.entries == _filtered(
        whole, lambda e: e.recorded_at <= at[3] and overlaps(e.event_start, e.event_end, *window)
    )
    assert [e.version for e in found.entries] == [3, 4]

    with_fields = timeline(node, fields=["severity_score"], recorded_after=at[0], as_of=at[4])
    assert with_fields.entries == [
        e for e in timeline(node, fields=["severity_score"]).entries if at[0] < e.recorded_at <= at[4]
    ]
    assert [e.version for e in with_fields.entries] == [4]
    # Versions and `changed` are the unbounded timeline's.
    assert with_fields.entries[0].changed == whole.entries[3].changed


@pytest.mark.spec("req-grid-history-query-4")
def test_a_subject_absent_at_as_of_is_answered_not_raised() -> None:
    retired_before = _create("retired-before")
    assert delete_node(retired_before, caller_context=_ctx()).success
    retired_after = _create("retired-after")
    a = _create("endpoint-a")
    b = _create("endpoint-b")
    edge = _edge(a, b)
    instant = timezone.now()
    created_after = _create("created-after")
    assert delete_node(retired_after, caller_context=_ctx()).success
    assert delete_edge_by_entity(edge.entity_id, caller_context=_ctx()).success
    late_edge = _edge(a, b)

    not_yet = timeline(created_after, as_of=instant)
    assert (not_yet.entries, not_yet.present) == ([], False)
    assert (not_yet.first, not_yet.last) == (None, None)
    gone = timeline(retired_before, as_of=instant)
    assert gone.last is not None and gone.last.change == CHANGE_RETIRED and not gone.present
    still = timeline(retired_after, as_of=instant)
    assert still.present and all(e.change != CHANGE_RETIRED for e in still.entries)
    assert timeline(edge, as_of=instant).present
    assert not timeline(edge).present
    assert not timeline(late_edge, as_of=instant).present

    answer = timelines([created_after, retired_before, retired_after, edge, late_edge], as_of=instant)
    assert answer.absent == [str(created_after), str(retired_before), str(late_edge.entity_id)]
    assert (answer.missing, answer.untracked) == ([], [])


@pytest.mark.spec("req-grid-history-query-5")
def test_a_backdated_record_is_absent_as_of_an_instant_before_it_was_recorded(moment_on_observed_at: None) -> None:
    instant = timezone.now()
    backdated = _create("backdated", observed_at="2020-06-01T00:00:00Z")
    [entry] = timeline(backdated).entries
    assert entry.event_start is not None and entry.event_start < instant < entry.recorded_at

    as_known = timeline(backdated, as_of=instant)
    assert (as_known.entries, as_known.present) == ([], False)
    covering = (dt.datetime(2020, 1, 1, tzinfo=dt.UTC), dt.datetime(2021, 1, 1, tzinfo=dt.UTC))
    assert timeline(backdated, event_window=covering).entries == [entry]
    assert timeline(backdated, as_of=instant, event_window=covering).entries == []
    assert timelines([backdated], as_of=instant, event_window=covering).absent == [str(backdated)]


@pytest.mark.spec("req-grid-history-query-6")
def test_many_subjects_bounded_equal_one_by_one_in_the_same_statements() -> None:
    changed = _create("changed", severity_score=1)
    leaf = _leaf("leaf")
    other = _create("other")
    edge = _edge(changed, other)
    instant = timezone.now()
    _patch(changed, severity_score=2)
    retired = _create("retired")
    assert delete_node(retired, caller_context=_ctx()).success
    subjects = [changed, leaf, other, edge, retired]

    bounded = timelines(subjects, as_of=instant)
    for subject in subjects:
        assert bounded.timeline(subject) == timeline(subject, as_of=instant)

    def statements(**bounds: Any) -> int:
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            timelines([str(s.entity_id) if isinstance(s, Edge) else str(s) for s in subjects], **bounds)
        return len(captured.captured_queries)

    assert statements(as_of=instant, recorded_after=instant - dt.timedelta(hours=1)) == statements()


@pytest.mark.spec("req-grid-history-query-7")
def test_the_counts_are_the_whole_history() -> None:
    node, at = _five_versions()
    whole = timeline(node)
    cut = timeline(node, as_of=at[1])
    assert (cut.recorded_versions, cut.expected_versions, cut.complete) == (
        whole.recorded_versions,
        whole.expected_versions,
        whole.complete,
    )
    assert (cut.recorded_versions, len(cut.entries)) == (5, 2)


@pytest.mark.spec("req-grid-history-query-8")
@pytest.mark.parametrize(
    "bounds",
    [
        {"as_of": dt.datetime(2026, 1, 1)},  # noqa: DTZ001 - the naive value is the case under test
        {"as_of": "2026-01-01T00:00:00Z"},
        {"as_of": dt.date(2026, 1, 1)},
        {"recorded_after": dt.datetime(2026, 2, 1, tzinfo=dt.UTC), "as_of": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)},
        {"recorded_after": dt.datetime(2026, 1, 1, tzinfo=dt.UTC), "as_of": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)},
        {"event_window": (dt.datetime(2026, 2, 1, tzinfo=dt.UTC), dt.datetime(2026, 1, 1, tzinfo=dt.UTC))},
        {"event_window": (dt.datetime(2026, 1, 1, tzinfo=dt.UTC),)},
        {"event_window": (dt.datetime(2026, 1, 1), dt.datetime(2026, 2, 1))},  # noqa: DTZ001
        {"actors": "admin"},
        {"actors": 7},
        {"batch_ids": str(uuid.uuid4())},
        {"actors": 1.5},
        {"batch_ids": 1.5},
    ],
)
def test_a_bad_bound_raises_before_any_read(bounds: dict[str, Any]) -> None:
    subject = str(uuid.uuid4())
    for call in (lambda: timeline(subject, **bounds), lambda: timelines([subject], **bounds)):
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured, pytest.raises(ValueError):
            call()
        assert not captured.captured_queries


@pytest.mark.spec("req-grid-history-query-8")
def test_bounds_compare_as_instants_across_a_daylight_saving_rollback() -> None:
    """01:45 before the rollback is earlier than 01:15 after it, though its wall time is later."""
    zone = zoneinfo.ZoneInfo("America/New_York")
    earlier = dt.datetime(2026, 11, 1, 1, 45, tzinfo=zone)
    later = dt.datetime(2026, 11, 1, 1, 15, tzinfo=zone, fold=1)
    node = _create("rollback")
    assert timeline(node, recorded_after=earlier, as_of=later).entries == []
    assert timeline(node, event_window=(earlier, later)).entries == []
    with pytest.raises(ValueError):
        timeline(node, recorded_after=later, as_of=earlier)
    with pytest.raises(ValueError):
        timeline(node, event_window=(later, earlier))


@pytest.mark.spec("req-grid-history-query-9")
def test_a_bounded_read_is_a_history_read(as_actor: Any) -> None:  # noqa: F811
    node = _create("guarded")
    instant = timezone.now()
    as_actor("bounded-reader", caps.READ_CAPABILITY)
    for call in (lambda: timeline(node, as_of=instant), lambda: timelines([node], as_of=instant)):
        with (
            CaptureQueriesContext(connections[SEARCH_READONLY]) as captured,
            pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY),
        ):
            call()
        assert not captured.captured_queries


@pytest.mark.spec("req-grid-history-query-10")
def test_no_second_read_path() -> None:
    for retired in ("between", "latest_before", "as_of"):
        assert not hasattr(HistoryService, retired)
    node, at = _five_versions()
    instance = PgNode.objects.get(entity_id=node)
    service = HistoryService(instance)
    assert service.timeline(as_of=at[2]) == timeline(instance, as_of=at[2])
    assert service.timeline(["severity_score"], recorded_after=at[0]) == timeline(
        instance, fields=["severity_score"], recorded_after=at[0]
    )


@pytest.mark.spec("req-grid-history-query-11")
def test_first_and_last_are_the_ends_of_the_entries() -> None:
    node, at = _five_versions()
    whole = timeline(node)
    assert (whole.first, whole.last) == (whole.entries[0], whole.entries[-1])
    window = timeline(node, recorded_after=at[0], as_of=at[3])
    assert (window.first, window.last) == (whole.entries[1], whole.entries[3])


@pytest.mark.spec("req-grid-history-query-12")
def test_actor_and_batch_filters(as_actor: Any) -> None:  # noqa: F811
    first_batch = str(uuid.uuid7())
    made = create_node("grid_fixtures__node", {"name": "who"}, caller_context=CallerContext(batch_id=first_batch))
    assert made.success, made.errors
    node = uuid.UUID(str(made.entity_id))
    writer = as_actor("writer", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY, caps.WRITE_CAPABILITY)
    second_batch = str(uuid.uuid7())
    labelled = CallerContext(
        user=writer.user, batch_id=second_batch, batch_name="as-of test", batch_description="a write by a named actor"
    )
    set_history_user(writer.user)  # the history row's actor comes from the history user context
    try:
        patched = patch_node(node, {"description": "by writer"}, caller_context=labelled)
    finally:
        set_history_user(None)
    assert patched.success, patched.errors

    whole = timeline(node)
    by_writer = timeline(node, actors=[writer.user.pk])
    assert by_writer.entries == [e for e in whole.entries if e.actor == writer.user.pk]
    assert [e.version for e in by_writer.entries] == [2]
    no_user = timeline(node, actors=[None])
    assert no_user.entries == [e for e in whole.entries if e.actor is None]
    assert [e.version for e in timeline(node, batch_ids=[first_batch]).entries] == [1]
    assert [e.version for e in timeline(node, batch_ids=[uuid.UUID(second_batch), first_batch]).entries] == [1, 2]
    assert timeline(node, batch_ids=[]).entries == []
    assert timelines([node], actors=[writer.user.pk]).timelines[str(node)] == by_writer
