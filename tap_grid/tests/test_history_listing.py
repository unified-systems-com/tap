"""What existed at an instant (``req-grid-history-as-of``, spec-grid-history.md).

``edges_as_of()`` and ``nodes_as_of()`` list the edges and nodes that existed at an instant,
including one retired since, which a live read never returns. Rows use the neutral
grid_fixtures ``PgNode`` and ``PgLeaf`` and the unconstrained ``PG_LINKS`` and ``ALT_LINK``
edges. The reads run on ``search_readonly``, so these tests commit their writes
(``transaction=True``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import pytest
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap.db_aliases import SEARCH_READONLY
from tap_auth import capabilities as caps
from tap_grid.grid_tables import history_tables
from tap_grid.gryphon import read_scope
from tap_grid.history import (
    EdgesAsOf,
    HistoryNotTracked,
    NodesAsOf,
    edges_as_of,
    nodes_as_of,
    timelines,
)
from tap_grid.models import Edge, Entity
from tap_grid.services import (
    create_edge,
    delete_edge_by_entity,
    delete_node,
    patch_edge,
    purge_node,
)
from tap_grid.tests.test_history_scope import UNTRACKED_TYPE, untracked_model  # noqa: F401 - a fixture, used by name
from tap_grid.tests.test_history_timeline import BOTH_DBS, LINK, NODE, _create, _ctx, _patch, as_actor  # noqa: F401
from tap_grid.tests.test_history_timelines import LEAF, _leaf, untracked_row  # noqa: F401 - a fixture, used by name

pytestmark = pytest.mark.django_db(transaction=True, databases=BOTH_DBS)

ALT = "ALT_LINK__grid_fixtures"


def _edge(a: uuid.UUID, b: uuid.UUID, edge_type: str = LINK, **properties: Any) -> Edge:
    return create_edge(Entity.objects.get(pk=a), Entity.objects.get(pk=b), edge_type, properties or {"w": 1})


def _retire_edge(edge: Edge) -> None:
    assert delete_edge_by_entity(edge.entity_id, caller_context=_ctx()).success


def _retire(node: uuid.UUID) -> None:
    assert delete_node(node, caller_context=_ctx()).success


def _ids(answer: EdgesAsOf | NodesAsOf) -> list[str]:
    return [row.entity_id for row in answer.rows]


def _history_reads(captured: CaptureQueriesContext) -> list[str]:
    return [q["sql"] for q in captured.captured_queries if any(f'"{t}"' in q["sql"] for t in history_tables())]


def _reads(captured: CaptureQueriesContext) -> list[str]:
    """The statements that read rows: everything but the transaction's own bookkeeping."""
    return [q["sql"] for q in captured.captured_queries if q["sql"].lstrip().upper().startswith("SELECT")]


# ---------------------------------------------------------------------------
# -1 to -3: retired since, created since, values as of the instant
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-1")
def test_an_edge_and_a_node_retired_since_are_listed_with_what_they_held(settings: Any) -> None:
    a, b = _create("a", severity_score=1), _create("b")
    edge = _edge(a, b, w=1)
    gone_node, gone_a, gone_b = _create("gone"), _create("gone-a"), _create("gone-b")
    gone_edge = _edge(gone_a, gone_b)
    orphan = _create("orphan")
    instant = timezone.now()
    _retire_edge(edge)
    _retire(a)
    settings.DEBUG = True  # purge is a development verb (req-grid-service-purge)
    assert purge_node(gone_node, reason="test_purge").success
    assert purge_node(gone_a, reason="test_purge").success
    # A subject whose entity row is gone while a history row of it remains.
    PgNode.all_objects.filter(entity_id=orphan).delete()
    Entity.objects.filter(pk=orphan).delete()
    assert PgNode.history.filter(entity_id=orphan).exists()

    edges = edges_as_of([LINK], as_of=instant, sources=[a, gone_a])
    assert _ids(edges) == [str(edge.entity_id)]
    [row] = edges.rows
    assert (row.retired_since, row.properties, row.edge_type) == (True, {"w": 1}, LINK)
    assert (row.from_entity_id, row.to_entity_id) == (str(a), str(b))
    assert str(gone_edge.entity_id) not in _ids(edges)

    nodes = nodes_as_of(NODE, as_of=instant, ids=[a, b, gone_node, orphan])
    assert sorted(_ids(nodes)) == sorted([str(a), str(b)])
    by_id = {row.entity_id: row for row in nodes.rows}
    assert by_id[str(a)].retired_since and by_id[str(a)].values["severity_score"] == 1
    assert not by_id[str(b)].retired_since
    assert _ids(nodes) == sorted(_ids(nodes))  # entity id order


@pytest.mark.spec("req-grid-history-as-of-2")
def test_created_since_is_not_listed_and_created_by_then_is() -> None:
    a, b = _create("a"), _create("b")
    early = _edge(a, b)
    instant = timezone.now()
    late_node = _create("late")
    late_edge = _edge(a, b)

    assert _ids(edges_as_of([LINK], as_of=instant, sources=[a])) == [str(early.entity_id)]
    assert str(late_edge.entity_id) in _ids(edges_as_of([LINK], as_of=timezone.now(), sources=[a]))
    assert sorted(_ids(nodes_as_of(NODE, as_of=instant, ids=[a, b, late_node]))) == sorted([str(a), str(b)])


@pytest.mark.spec("req-grid-history-as-of-3")
def test_a_row_changed_since_is_listed_with_its_earlier_values_and_time() -> None:
    a, b = _create("a", severity_score=1, description="first"), _create("b")
    edge = _edge(a, b, w=1)
    before = timelines([a, edge], as_of=timezone.now())
    instant = timezone.now()
    _patch(a, severity_score=9)
    assert patch_edge(edge.entity_id, {"properties": {"w": 2}}, caller_context=_ctx()).success

    [edge_row] = edges_as_of([LINK], as_of=instant, targets=[b]).rows
    assert edge_row.properties == {"w": 1}
    assert edge_row.recorded_at == before.timeline(edge).last.recorded_at  # type: ignore[union-attr]
    [node_row] = nodes_as_of(NODE, as_of=instant, ids=[a]).rows
    assert node_row.values["severity_score"] == 1
    assert node_row.recorded_at == before.timeline(a).last.recorded_at  # type: ignore[union-attr]
    assert not node_row.retired_since

    [named] = nodes_as_of(NODE, as_of=instant, ids=[a], fields=["description"]).rows
    assert named.values == {"description": "first"}


# ---------------------------------------------------------------------------
# -4: agreement with timelines()
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-4")
def test_the_listing_agrees_with_timelines_on_every_row_both_are_asked_about() -> None:
    hub, other = _create("hub"), _create("other")
    nodes = {name: _create(name, severity_score=1) for name in ("kept", "changed", "retired")}
    outside = _create("outside")
    edges = {
        "kept": _edge(hub, nodes["kept"]),
        "changed": _edge(hub, nodes["changed"], w=1),
        "retired": _edge(hub, nodes["retired"], ALT),
        "alt": _edge(hub, nodes["kept"], ALT),
    }
    elsewhere = _edge(other, outside)
    instant = timezone.now()
    _patch(nodes["changed"], severity_score=5)
    _retire(nodes["retired"])
    assert patch_edge(edges["changed"].entity_id, {"properties": {"w": 2}}, caller_context=_ctx()).success
    _retire_edge(edges["retired"])
    nodes["created"] = _create("created")
    edges["created"] = _edge(hub, nodes["created"])

    asked_nodes = [hub, *nodes.values()]
    listed = nodes_as_of(NODE, as_of=instant, ids=asked_nodes)
    truth = timelines(asked_nodes, as_of=instant)
    for row in listed.rows:
        found = truth.timeline(row.entity_id)
        assert found.present and found.last is not None
        assert (row.values, row.recorded_at) == (found.last.values, found.last.recorded_at)
    unlisted = {str(n) for n in asked_nodes} - set(_ids(listed))
    assert unlisted == {str(nodes["created"])}
    assert all(not truth.timeline(n).present for n in unlisted)
    # A node left out of ``ids`` is outside the answer although it existed.
    assert str(outside) not in _ids(listed) and timelines([outside], as_of=instant).timeline(outside).present

    asked_edges = list(edges.values())
    listed_edges = edges_as_of([LINK, ALT], as_of=instant, sources=[hub])
    edge_truth = timelines(asked_edges, as_of=instant)
    for edge_row in listed_edges.rows:
        found = edge_truth.timeline(edge_row.entity_id)
        assert found.present and found.last is not None
        assert edge_row.properties == found.last.values["properties"]
        assert edge_row.recorded_at == found.last.recorded_at
    unlisted_edges = {str(e.entity_id) for e in asked_edges} - set(_ids(listed_edges))
    assert unlisted_edges == {str(edges["created"].entity_id)}
    assert all(not edge_truth.timeline(e).present for e in unlisted_edges)
    # An edge attached to none of the named nodes is outside the answer although it existed.
    assert str(elsewhere.entity_id) not in _ids(listed_edges)
    assert timelines([elsewhere], as_of=instant).timeline(elsewhere).present


@pytest.mark.spec("req-grid-history-as-of-4")
def test_the_last_row_is_the_greatest_history_id_not_the_latest_time() -> None:
    node = _create("reordered", severity_score=1)
    _patch(node, severity_score=2)
    first, second = PgNode.history.filter(entity_id=node).order_by("history_id")
    # The later row carries the earlier time: append order still decides which is last.
    PgNode.history.filter(pk=second.pk).update(history_date=first.history_date - dt.timedelta(seconds=5))
    instant = timezone.now()

    [row] = nodes_as_of(NODE, as_of=instant, ids=[node]).rows
    found = timelines([node], as_of=instant).timeline(node)
    assert row.values["severity_score"] == 2 == found.last.values["severity_score"]  # type: ignore[union-attr]
    assert row.recorded_at == found.last.recorded_at  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# -5: endpoints named, filtered and reported
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-5")
def test_sources_targets_and_both_return_exactly_the_edges_attached() -> None:
    a, b, c = _create("a"), _create("b"), _create("c")
    ab, ac, cb = _edge(a, b), _edge(a, c), _edge(c, b)
    ab_alt = _edge(a, b, ALT)
    instant = timezone.now()

    def listed(**filters: Any) -> set[str]:
        return set(_ids(edges_as_of([LINK], as_of=instant, **filters)))

    assert listed(sources=[a]) == {str(ab.entity_id), str(ac.entity_id)}
    assert listed(targets=[b]) == {str(ab.entity_id), str(cb.entity_id)}
    assert listed(sources=[a], targets=[b]) == {str(ab.entity_id)}
    assert listed(sources=[a, c]) == {str(ab.entity_id), str(ac.entity_id), str(cb.entity_id)}
    assert str(ab_alt.entity_id) in _ids(edges_as_of([LINK, ALT], as_of=instant, sources=[a]))
    for row in edges_as_of([LINK], as_of=instant, sources=[a]).rows:
        assert (row.source_present, row.target_present) == (True, True)


@pytest.mark.spec("req-grid-history-as-of-5")
def test_endpoint_presence_is_false_when_absent_and_unknown_when_it_cannot_be_judged(untracked_row: Any) -> None:  # noqa: F811
    a = _create("a")
    absent, gappy_empty, gappy_present = _create("absent"), _create("gappy-empty"), _create("gappy-present")
    rowless = _create("rowless")
    _patch(gappy_present, severity_score=2)
    instant = timezone.now()
    # Edges are written after the instant is taken would not be listed, so they are written
    # before it and the endpoints' histories are then arranged.
    edges = {
        "absent": _edge(a, absent),
        "gappy_empty": _edge(a, gappy_empty),
        "gappy_present": _edge(a, gappy_present),
        "untracked": _edge(a, untracked_row.entity_id),
        "rowless": _edge(a, rowless),
    }
    as_of = timezone.now()
    # ``absent`` did not exist at the instant: its only row is moved after it.
    PgNode.history.filter(entity_id=absent).update(history_date=as_of + dt.timedelta(seconds=30))
    Entity.objects.filter(pk=absent).update(version=1)
    # ``gappy_empty`` lost its only row recorded by the instant; its version says one existed.
    PgNode.history.filter(entity_id=gappy_empty).delete()
    # ``gappy_present`` lost a row and keeps one that reads present.
    PgNode.history.filter(entity_id=gappy_present).order_by("history_id").first().delete()
    # ``rowless`` lost its entity row around the service layer; the edge's own entity row and history remain.
    rowless_edge = edges["rowless"].entity_id
    # Raw deletes: no signal runs, so no history row is written and nothing cascades.
    Edge.all_objects.filter(entity_id=rowless_edge)._raw_delete(using="default")
    PgNode.all_objects.filter(entity_id=rowless)._raw_delete(using="default")
    Entity.objects.filter(pk=rowless)._raw_delete(using="default")
    assert Entity.objects.filter(pk=rowless_edge).exists() and not Entity.objects.filter(pk=rowless).exists()
    assert instant < as_of

    rows = {row.entity_id: row for row in edges_as_of([LINK], as_of=as_of, sources=[a]).rows}
    assert set(rows) == {str(e.entity_id) for e in edges.values()}  # every edge is still listed
    assert rows[str(edges["absent"].entity_id)].target_present is False
    assert rows[str(edges["gappy_empty"].entity_id)].target_present is None
    assert rows[str(edges["gappy_present"].entity_id)].target_present is None
    assert rows[str(edges["untracked"].entity_id)].target_present is None
    assert rows[str(rowless_edge)].target_present is None
    assert all(row.source_present is True for row in rows.values())


# ---------------------------------------------------------------------------
# -6, -7, -9: authorization, call problems, empty inputs
# ---------------------------------------------------------------------------


def _calls(node: uuid.UUID, instant: dt.datetime) -> list[Any]:
    return [
        lambda: edges_as_of([LINK], as_of=instant, sources=[node]),
        lambda: nodes_as_of(NODE, as_of=instant, ids=[node]),
    ]


@pytest.mark.spec("req-grid-history-as-of-6")
@pytest.mark.parametrize(
    ("held", "missing"),
    [
        (caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY),
        (caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY),
    ],
)
def test_each_capability_is_required_before_any_statement(as_actor: Any, held: str, missing: str) -> None:  # noqa: F811
    node = _create("guarded")
    instant = timezone.now()
    as_actor(f"listing-{held}", held)
    for call in _calls(node, instant):
        with (
            CaptureQueriesContext(connections[SEARCH_READONLY]) as captured,
            pytest.raises(PermissionDenied, match=missing),
        ):
            call()
        assert not captured.captured_queries


@pytest.mark.spec("req-grid-history-as-of-6")
def test_a_caller_holding_both_is_authorized_once_per_call(as_actor: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from tap_auth import policy

    a, b = _create("a"), _create("b")
    _edge(a, b)
    instant = timezone.now()
    as_actor("listing-both", caps.READ_CAPABILITY, caps.READ_HISTORY_CAPABILITY)
    seen: list[str] = []
    real = policy.authorize

    def counting(ctx: Any, capability: str, **kwargs: Any) -> Any:
        seen.append(capability)
        return real(ctx, capability, **kwargs)

    monkeypatch.setattr(policy, "authorize", counting)
    for call in _calls(a, instant):
        seen.clear()
        assert call().rows
        assert sorted(seen) == sorted([caps.READ_HISTORY_CAPABILITY, caps.READ_CAPABILITY])


@pytest.mark.spec("req-grid-history-as-of-7")
def test_a_problem_with_the_call_raises_and_names_the_argument(untracked_row: Any) -> None:  # noqa: F811
    node = _create("subject")
    now = timezone.now()
    problems: list[tuple[Any, str]] = [
        (lambda: nodes_as_of(NODE, as_of=dt.datetime(2026, 1, 1), ids=[node]), "as_of"),  # noqa: DTZ001 - naive on purpose
        (lambda: edges_as_of([LINK], as_of=dt.datetime(2026, 1, 1), sources=[node]), "as_of"),  # noqa: DTZ001
        (lambda: nodes_as_of(NODE, as_of=now + dt.timedelta(hours=1), ids=[node]), "as_of"),
        (lambda: edges_as_of([LINK], as_of=now + dt.timedelta(hours=1), sources=[node]), "as_of"),
        (lambda: edges_as_of(LINK, as_of=now, sources=[node]), "edge_types"),
        (lambda: edges_as_of([[]], as_of=now, sources=[node]), "edge_types"),  # type: ignore[list-item]
        (lambda: edges_as_of([LINK], as_of=now, sources=node), "sources"),  # type: ignore[arg-type]
        (lambda: edges_as_of([LINK], as_of=now, targets=str(node)), "targets"),
        (lambda: nodes_as_of(NODE, as_of=now, ids=node), "ids"),  # type: ignore[arg-type]
        (lambda: edges_as_of([LINK], as_of=now), "sources"),
        (lambda: edges_as_of(["NO_SUCH_EDGE__nowhere"], as_of=now, sources=[node]), "edge_types"),
        (lambda: nodes_as_of("no_such__type", as_of=now, ids=[node]), "entity_type"),
        (lambda: nodes_as_of("edge", as_of=now), "entity_type"),
        (lambda: nodes_as_of(NODE, as_of=now, ids=[node], fields=["no_such_field"]), "no_such_field"),
        (lambda: nodes_as_of(NODE, as_of=now, ids=["not-an-id"]), "ids"),
    ]
    for call, named in problems:
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured, pytest.raises(ValueError, match=named):
            call()
        assert not captured.captured_queries, named
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured, pytest.raises(HistoryNotTracked):
        nodes_as_of(UNTRACKED_TYPE, as_of=now)
    assert not captured.captured_queries


@pytest.mark.spec("req-grid-history-as-of-9")
def test_an_empty_input_reads_nothing(as_actor: Any) -> None:  # noqa: F811
    a, b = _create("a"), _create("b")
    _edge(a, b)
    instant = timezone.now()
    empties: list[Any] = [
        lambda: edges_as_of([], as_of=instant, sources=[a]),
        lambda: edges_as_of([LINK], as_of=instant, sources=[]),
        lambda: edges_as_of([LINK], as_of=instant, sources=[], targets=[b]),
        lambda: edges_as_of([LINK], as_of=instant, sources=[], targets=[]),
        lambda: edges_as_of([LINK], as_of=instant, targets=[]),
        lambda: edges_as_of([LINK], as_of=instant, sources=[a], targets=[]),
        lambda: nodes_as_of(NODE, as_of=instant, ids=[]),
    ]
    for call in empties:
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            answer = call()
        assert (answer.rows, answer.incomplete) == ([], [])
        assert not captured.captured_queries

    # Rule 8 comes first: an empty input does not excuse a problem elsewhere in the call.
    with pytest.raises(ValueError, match="edge_types"):
        edges_as_of(["NO_SUCH_EDGE__nowhere"], as_of=instant, sources=[])
    with pytest.raises(ValueError, match="no_such_field"):
        nodes_as_of(NODE, as_of=instant, ids=[], fields=["no_such_field"])

    as_actor("listing-empty", caps.READ_CAPABILITY)
    for call in empties:
        with pytest.raises(PermissionDenied, match=caps.READ_HISTORY_CAPABILITY):
            call()


# ---------------------------------------------------------------------------
# -8: the statement budget
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-8")
def test_statements_follow_the_history_tables_touched_never_the_rows() -> None:
    hub = _create("hub")
    few = [_create(f"few-{i}") for i in range(10)]
    for node in few:
        _edge(hub, node)
    other_hub = _create("other-hub")
    many = [_create(f"many-{i}") for i in range(60)]
    for node in many:
        _edge(other_hub, node)
    mixed_hub = _create("mixed-hub")
    for node in few:
        _edge(mixed_hub, node)
    _edge(mixed_hub, _leaf("a-leaf"))
    instant = timezone.now()

    def reads(source: uuid.UUID, expected_rows: int) -> list[str]:
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            assert len(edges_as_of([LINK], as_of=instant, sources=[source]).rows) == expected_rows
        return _reads(captured)

    ten, sixty, mixed = reads(hub, 10), reads(other_hub, 60), reads(mixed_hub, 11)
    assert len(ten) == len(sixty) == 3  # the edge table, the spine, the one endpoint type
    assert len(mixed) == len(ten) + 1  # one more endpoint node type, one more statement
    for statement in sixty:
        assert "ANY(" in statement and " IN (%s" not in statement  # ids bound as one array

    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert len(nodes_as_of(NODE, as_of=instant, ids=many).rows) == 60
    assert len(_reads(captured)) == 1 == len(_history_reads(captured))
    with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
        assert len(nodes_as_of(NODE, as_of=instant).rows) >= 60
    assert len(_reads(captured)) == 1


# ---------------------------------------------------------------------------
# -10: incomplete histories
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-10")
def test_an_incomplete_history_is_stated_for_its_subject() -> None:
    whole = _create("whole", severity_score=1)
    gappy = _create("gappy", severity_score=1)
    _patch(gappy, severity_score=2)
    _patch(gappy, severity_score=3)
    lost = _create("lost")
    instant = timezone.now()
    middle = PgNode.history.filter(entity_id=gappy).order_by("history_id")[1]
    PgNode.history.filter(history_id=middle.history_id).delete()
    # ``lost`` has no row left at all: it is not listed, and it is named so the caller knows.
    PgNode.history.filter(entity_id=lost).delete()

    answer = nodes_as_of(NODE, as_of=instant, ids=[whole, gappy, lost])
    by_id = {row.entity_id: row for row in answer.rows}
    assert set(by_id) == {str(whole), str(gappy)}
    assert by_id[str(whole)].complete and not by_id[str(gappy)].complete
    assert sorted(answer.incomplete) == sorted([str(gappy), str(lost)])

    a, b = _create("a"), _create("b")
    edge, sound = _edge(a, b), _edge(a, b)
    assert patch_edge(edge.entity_id, {"properties": {"w": 2}}, caller_context=_ctx()).success
    later = timezone.now()
    Edge.history.filter(entity_id=edge.entity_id).order_by("history_id").first().delete()
    edges = edges_as_of([LINK], as_of=later, sources=[a])
    flags = {row.entity_id: row.complete for row in edges.rows}
    assert flags == {str(edge.entity_id): False, str(sound.entity_id): True}
    assert edges.incomplete == [str(edge.entity_id)]


# ---------------------------------------------------------------------------
# -11: between the spine's clock read and the history's
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-11")
def test_a_read_between_the_two_clock_reads_is_answered_as_history_says() -> None:
    saved = _create("saved", severity_score=1)
    retired = _create("retired")
    _patch(saved, severity_score=2)
    _retire(retired)
    # Every time is set in the past, a known interval apart, so ``between`` is not a future instant.
    base = timezone.now() - dt.timedelta(minutes=5)
    between = base + dt.timedelta(seconds=10)
    for node in (saved, retired):
        first = PgNode.history.filter(entity_id=node).order_by("history_id").first()
        PgNode.history.filter(pk=first.pk).update(history_date=base)
    # An ordinary save writes history first: history at +5 s, the spine at +15 s.
    last_save = PgNode.history.filter(entity_id=saved).order_by("history_id").last()
    PgNode.history.filter(pk=last_save.pk).update(history_date=base + dt.timedelta(seconds=5))
    Entity.objects.filter(pk=saved).update(updated_at=base + dt.timedelta(seconds=15))
    # A retirement writes the spine first: the spine at +5 s, history at +15 s.
    last_retire = PgNode.history.filter(entity_id=retired).order_by("history_id").last()
    PgNode.history.filter(pk=last_retire.pk).update(history_date=base + dt.timedelta(seconds=15))
    Entity.objects.filter(pk=retired).update(
        updated_at=base + dt.timedelta(seconds=5), deleted_at=base + dt.timedelta(seconds=5)
    )

    answer = nodes_as_of(NODE, as_of=between, ids=[saved, retired])
    by_id = {row.entity_id: row for row in answer.rows}
    truth = timelines([saved, retired], as_of=between)
    assert by_id[str(saved)].values["severity_score"] == 2  # recorded at +5 s, though the spine says +15 s
    assert str(retired) in by_id and by_id[str(retired)].retired_since  # retired in history only at +15 s
    assert all(truth.timeline(n).present for n in (saved, retired))


# ---------------------------------------------------------------------------
# -13: the scope comes from the read scope's one definition
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-13")
def test_the_listings_follow_the_read_scopes_one_definition(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = _create("a"), _create("b")
    marked = _create("hidden-by-scope")
    retired = _create("retired-later")
    plain, to_marked, from_marked = _edge(a, b), _edge(a, marked), _edge(marked, b)
    # Two edges that lose their creation row and keep a version recorded after the instant: neither
    # is listed, and each is named in ``incomplete`` unless the scope hides one of its endpoints.
    gap_plain, gap_marked = _edge(a, b), _edge(a, marked)
    instant = timezone.now()
    _retire(retired)
    for gappy in (gap_plain, gap_marked):
        assert patch_edge(gappy.entity_id, {"properties": {"w": 2}}, caller_context=_ctx()).success
        Edge.history.filter(entity_id=gappy.entity_id).order_by("history_id").first().delete()
    everything = [a, b, marked, retired]

    def live() -> set[str]:
        relation = read_scope.node_relation(read_scope.DEFAULT_SCOPE, None, db_alias=SEARCH_READONLY)
        return {str(pk) for pk in relation.filter(pk__in=everything).values_list("pk", flat=True)}

    def live_edges() -> set[str]:
        relation = read_scope.edge_relation(read_scope.DEFAULT_SCOPE, db_alias=SEARCH_READONLY)
        return {str(pk) for pk in relation.filter(edge_type=LINK).values_list("entity_id", flat=True)}

    assert live() == {str(a), str(b), str(marked)}
    assert set(_ids(nodes_as_of(NODE, as_of=instant, ids=everything))) == {str(n) for n in everything}
    before = edges_as_of([LINK], as_of=instant, sources=[a, marked])
    assert len(before.rows) == 3
    assert sorted(before.incomplete) == sorted([str(gap_plain.entity_id), str(gap_marked.entity_id)])

    real = read_scope.entity_scope_filters

    def also_hides_the_marked_row(scope: read_scope.ReadScope, entity_path: str) -> dict[str, Any]:
        name = f"{entity_path}__name__regex" if entity_path else "name__regex"
        return {**real(scope, entity_path), name: r"^(?!hidden-)"}

    monkeypatch.setattr(read_scope, "entity_scope_filters", also_hides_the_marked_row)

    assert live() == {str(a), str(b)}
    # The retired row is admitted by the replaced definition and still listed; the marked row is hidden.
    assert set(_ids(nodes_as_of(NODE, as_of=instant, ids=everything))) == {str(a), str(b), str(retired)}
    # A live read hides an edge when the scope hides either endpoint, and the listing does the same.
    assert live_edges() == {str(plain.entity_id), str(gap_plain.entity_id)}
    listed = edges_as_of([LINK], as_of=instant, sources=[a, marked])
    assert _ids(listed) == [str(plain.entity_id)]
    assert {str(to_marked.entity_id), str(from_marked.entity_id)}.isdisjoint(_ids(listed))
    assert _ids(edges_as_of([LINK], as_of=instant, targets=[marked])) == []
    # An edge that is only named, never listed, is held to the same admission: no id of an edge
    # with a hidden endpoint comes back by either route.
    assert listed.incomplete == [str(gap_plain.entity_id)]
    assert edges_as_of([LINK], as_of=instant, targets=[marked]).incomplete == []

    # A definition that admits nobody: the live reads are empty, and so are both listings.
    def admits_nobody(scope: read_scope.ReadScope, entity_path: str) -> dict[str, Any]:
        key = f"{entity_path}__pk__in" if entity_path else "pk__in"
        return {**real(scope, entity_path), key: []}

    monkeypatch.setattr(read_scope, "entity_scope_filters", admits_nobody)
    assert live() == set() and live_edges() == set()
    nobody = nodes_as_of(NODE, as_of=instant, ids=everything)
    assert (nobody.rows, nobody.incomplete) == ([], [])
    no_edges = edges_as_of([LINK], as_of=instant, sources=[a, marked])
    assert (no_edges.rows, no_edges.incomplete) == ([], [])


# ---------------------------------------------------------------------------
# -14: one committed state per call
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-grid-history-as-of-14")
def test_a_call_reads_one_committed_state_unless_the_caller_holds_a_transaction() -> None:
    from django.db import transaction

    a, b = _create("a"), _create("b")
    _edge(a, b)
    instant = timezone.now()
    for call in _calls(a, instant):
        with CaptureQueriesContext(connections[SEARCH_READONLY]) as captured:
            assert call().rows
        statements = [q["sql"] for q in captured.captured_queries]
        first_read = next(i for i, text in enumerate(statements) if text.lstrip().upper().startswith("SELECT"))
        isolation = [i for i, text in enumerate(statements) if "REPEATABLE READ" in text.upper()]
        assert isolation and isolation[0] < first_read
        others = [
            text
            for text in statements
            if not text.lstrip().upper().startswith(("SELECT", "SET TRANSACTION", "BEGIN", "COMMIT"))
        ]
        assert not others, others

        with transaction.atomic(using=SEARCH_READONLY):
            Entity.objects.using(SEARCH_READONLY).filter(pk=a).exists()  # the caller's transaction has begun
            with CaptureQueriesContext(connections[SEARCH_READONLY]) as inside:
                assert call().rows
        assert not [q for q in inside.captured_queries if "REPEATABLE READ" in q["sql"].upper()]


@pytest.mark.spec("req-grid-history-as-of-14")
def test_a_failure_to_set_the_level_leaves_the_read_connection_out_of_any_transaction() -> None:
    a, b = _create("a"), _create("b")
    _edge(a, b)
    instant = timezone.now()
    connection = connections[SEARCH_READONLY]

    def refuse_the_level(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if sql.startswith("SET TRANSACTION"):
            raise RuntimeError("the level could not be set")
        return execute(sql, params, many, context)

    for call in _calls(a, instant):
        with connection.execute_wrapper(refuse_the_level), pytest.raises(RuntimeError, match="could not be set"):
            call()
        assert not connection.in_atomic_block
        assert connection.get_autocommit()
        assert call().rows  # the next call opens its own transaction and answers


@pytest.mark.spec("req-grid-history-as-of-14")
def test_a_transaction_opened_by_switching_autocommit_off_is_the_callers_too() -> None:
    a, b = _create("a"), _create("b")
    _edge(a, b)
    instant = timezone.now()
    connection = connections[SEARCH_READONLY]
    for call in _calls(a, instant):
        connection.set_autocommit(False)
        try:
            Entity.objects.using(SEARCH_READONLY).filter(pk=a).exists()  # the caller's transaction has begun
            assert not connection.in_atomic_block
            with CaptureQueriesContext(connection) as captured:
                assert call().rows
            assert not [q for q in captured.captured_queries if "SET TRANSACTION" in q["sql"].upper()]
            assert not [q for q in captured.captured_queries if "SAVEPOINT" in q["sql"].upper()]
        finally:
            connection.rollback()
            connection.set_autocommit(True)
