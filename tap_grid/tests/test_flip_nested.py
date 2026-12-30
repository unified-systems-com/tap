"""Nested FLIP as plain writes use it: per-key provenance (req-grid-flip-nested, Issue# 1171 - tap).

Covers what `nodes` and `edges` writes of a format "1" document need (owner ruling Q355a,
2026-12-28): a tracked field's per-key entries, a writer removing only its own or unowned keys,
change judged per key, the conversion of a field's single entry, every edge's `properties`, and
the dimensions map (rule 12). The `updates`, `remove`, `yield` and `replaces` clauses arrive with
their sections.

Two sources are two collector runs (`req-grift-yield` rule 1). Uses the neutral grid_fixtures
PgNode, whose `tags` is a JSON object, opted in per test.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap_grid import flip_keys
from tap_grid.caller_context import CallerContext
from tap_grid.dimension_names import declared
from tap_grid.flip_keys import SPINE_DIMENSIONS
from tap_grid.grift import grift_import
from tap_grid.grift.upgrade import build_header
from tap_grid.models import Edge, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import replace_node, write_batch
from tap_grid.write_identity import RUN_COLLECTOR, run_write_scope

_TYPE = "grid_fixtures__node"
_EDGE = "SCHEMA_LINK__grid_fixtures"


@pytest.fixture
def tracked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(PgNode, "FLIP_PER_KEY_FIELDS", ("tags",), raising=False)


@pytest.fixture
def dims() -> dict[str, str]:
    """Two declared dimensions, by name, with their node ids."""
    out = {}
    for name in ("flipnest.region", "flipnest.owner"):
        result = write_batch(
            [
                WriteOperation(
                    verb="create_node",
                    type_slug="dimension",
                    payload={"name": name, "usable_in_keys": False},
                    dimensions={"tap.graph": "web"},
                )
            ]
        )
        assert result.success, result.errors
        out[name] = declared(name).id
    return out


@contextlib.contextmanager
def _as(source: str | None) -> Iterator[None]:
    if source is None:
        yield
        return
    # Each source is one collector run: `component` or `component@configuration`. Two
    # configurations of one component are two sources (req-grift-yield rule 1, owner ruling 2026-12-28).
    component, _, configuration = source.partition("@")
    config_id = uuid.uuid5(uuid.NAMESPACE_URL, f"flipnest:{component}@{configuration}")
    with run_write_scope(RUN_COLLECTOR, f"flipnest:{component}", config_id):
        yield


def _doc(batch_id: str, nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {"entity_id": batch_id, "entity_type": "batch", "name": "b", "dimensions": {}},
                "batch_node": {"name": "b", "description": "", "description_json": None, "source": "t", "metadata": {}},
                "nodes": nodes,
                "edges": edges or [],
            }
        ],
    }
    document["metadata"] = build_header(document, unversioned=True)
    return document


def _node(entity_id: str, node: dict[str, Any], dimensions: Any = None) -> dict[str, Any]:
    return {
        "entity": {
            "entity_id": entity_id,
            "entity_type": _TYPE,
            "name": node.get("name", "n"),
            "dimensions": {} if dimensions is None else dimensions,
        },
        "node": {"name": "n", **node},
    }


def _import(source: str | None, nodes: list[dict[str, Any]], edges: list[dict[str, Any]] | None = None) -> str:
    batch_id = str(uuid.uuid4())
    with _as(source):
        result = grift_import(_doc(batch_id, nodes, edges))
    assert result.success, result.errors
    return batch_id


def _refused(source: str | None, nodes: list[dict[str, Any]]) -> Any:
    with _as(source):
        result = grift_import(_doc(str(uuid.uuid4()), nodes))
    assert not result.success
    return result


def _row(entity_id: str) -> PgNode:
    return cast(PgNode, PgNode.objects.get(entity_id=uuid.UUID(entity_id)))


def _codes(result: Any) -> set[str]:
    return {getattr(issue, "code", None) or issue.get("code") for issue in result.errors}


@pytest.mark.django_db
class TestTrackedField:
    @pytest.mark.spec("req-grid-flip-nested-2")
    def test_unlisted_field_keeps_one_entry_and_replaces_whole(self) -> None:
        nid = str(uuid.uuid4())
        _import("a", [_node(nid, {"tags": {"a": 1}})])
        second = _import("b", [_node(nid, {"tags": {"b": 2}})])
        row = _row(nid)
        assert row.tags == {"b": 2}
        assert row.flip_map["tags"] == second

    @pytest.mark.spec("req-grid-flip-nested-3")
    def test_each_source_key_has_its_own_entry(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        first = _import("b", [_node(nid, {"tags": {"a": 1}})])
        second = _import("a", [_node(nid, {"tags": {"x": 9}})])
        row = _row(nid)
        assert row.tags == {"a": 1, "x": 9}
        assert row.flip_map["tags"] == {"a": first, "x": second}

    def test_another_sources_key_survives_a_nodes_write(self, tracked: None) -> None:
        # Rule 5 in `nodes`: the end state of -4, with source A writing through `nodes`.
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        a_batch = _import("a", [_node(nid, {"tags": {"x": 9}})])
        b_batch = _import("b", [_node(nid, {"tags": {"a": 2}})])
        row = _row(nid)
        assert row.tags == {"a": 2, "x": 9}
        assert row.flip_map["tags"] == {"a": b_batch, "x": a_batch}

    @pytest.mark.spec("req-grid-flip-nested-5")
    def test_own_keys_are_removed(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        first = _import("b", [_node(nid, {"tags": {"a": 1, "b": 2}})])
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        row = _row(nid)
        assert row.tags == {"a": 1}
        assert row.flip_map["tags"] == {"a": first}

    def test_a_repeat_by_another_source_moves_no_entry(self, tracked: None) -> None:
        # Rule 4 per key, in `nodes`: the `nodes` part of -8.
        nid = str(uuid.uuid4())
        first = _import("b", [_node(nid, {"tags": {"a": 1}})])
        _import("a", [_node(nid, {"tags": {"a": 1}})])
        assert _row(nid).flip_map["tags"] == {"a": first}

    def test_a_changed_key_moves_to_its_writer(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        second = _import("a", [_node(nid, {"tags": {"a": 5}})])
        row = _row(nid)
        assert row.tags == {"a": 5}
        assert row.flip_map["tags"] == {"a": second}

    def test_a_single_entry_becomes_every_keys_entry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Rule 11: the field was written before it was tracked.
        nid = str(uuid.uuid4())
        first = _import("b", [_node(nid, {"tags": {"a": 1, "b": 2}})])
        assert _row(nid).flip_map["tags"] == first
        monkeypatch.setattr(PgNode, "FLIP_PER_KEY_FIELDS", ("tags",), raising=False)
        second = _import("a", [_node(nid, {"tags": {"x": 3}})])
        row = _row(nid)
        assert row.tags == {"a": 1, "b": 2, "x": 3}
        assert row.flip_map["tags"] == {"a": first, "b": first, "x": second}

    @pytest.mark.spec("req-grift-partial-update-14")
    def test_whole_null_is_refused_in_nodes(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        first = _import("b", [_node(nid, {"tags": {"a": 1}})])
        result = _refused("a", [_node(nid, {"tags": None})])
        assert "tracked_field_whole_null_refused" in _codes(result)
        row = _row(nid)
        assert row.tags == {"a": 1}
        assert row.flip_map["tags"] == {"a": first}

    def test_whole_null_is_refused_in_a_keep_absent_replace(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        result = replace_node(
            uuid.UUID(nid), {"name": "n", "tags": None}, caller_context=CallerContext(batch_id=str(uuid.uuid7())),
            absent="keep",
        )
        assert not result.success
        assert "tracked_field_whole_null_refused" in str(result.errors)
        assert _row(nid).tags == {"a": 1}

    def test_a_full_replace_replaces_the_field_whole(self, tracked: None) -> None:
        # Owner ruling Q355b: only a keep-absent replace keeps other sources' keys.
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        result = replace_node(
            uuid.UUID(nid), {"name": "n", "tags": {"x": 2}}, caller_context=CallerContext(batch_id=str(uuid.uuid7()))
        )
        assert result.success, result.errors
        row = _row(nid)
        assert row.tags == {"x": 2}
        assert set(row.flip_map["tags"]) == {"x"}


@pytest.mark.django_db
class TestEdgeProperties:
    @pytest.mark.spec("req-grid-flip-nested-7")
    def test_every_edge_types_properties_are_tracked_per_key(self) -> None:
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

        def edge(properties: dict[str, Any]) -> dict[str, Any]:
            body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE, "properties": properties}
            return {"entity": {"entity_id": eid, "entity_type": "edge", "dimensions": {}}, "edge": body}

        nodes = [_node(a, {"name": "a"}), _node(b, {"name": "b"})]
        first = _import("b", nodes, [edge({"x": 1, "y": 2})])
        second = _import("a", nodes, [edge({"z": 3})])
        row = Edge.objects.get(entity_id=uuid.UUID(eid))
        assert row.properties == {"x": 1, "y": 2, "z": 3}
        assert row.flip_map["properties"] == {"x": first, "y": first, "z": second}
        assert flip_keys.tracked_fields(Edge) == frozenset({"properties"})


@pytest.mark.django_db
class TestDimensions:
    def _ids(self, nid: str) -> dict[str, Any]:
        return dict(Entity.objects.get(pk=uuid.UUID(nid)).dimensions)

    @pytest.mark.spec("req-grid-flip-nested-14")
    def test_another_sources_dimension_survives(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        _import("a", [_node(nid, {}, {"flipnest.region": "eu", "flipnest.owner": "ops"})])
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        stored = self._ids(nid)
        assert stored[dims["flipnest.owner"]]["v"] == "ops"
        assert stored[dims["flipnest.region"]]["v"] == "eu"

    @pytest.mark.spec("req-grid-flip-nested-15")
    def test_a_source_clears_its_own_dimensions(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        _import("a", [_node(nid, {}, {"flipnest.region": "eu", "flipnest.owner": "ops"})])
        _import("b", [_node(nid, {}, {})])
        stored = self._ids(nid)
        assert dims["flipnest.region"] not in stored
        assert stored[dims["flipnest.owner"]]["v"] == "ops"
        assert dims["flipnest.region"] not in _row(nid).flip_map.get(SPINE_DIMENSIONS, {})

    @pytest.mark.spec("req-grid-flip-nested-16")
    def test_dimension_entries_live_under_spine_dimensions(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        b_batch = _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        a_batch = _import("a", [_node(nid, {}, {"flipnest.owner": "ops"})])
        entries = _row(nid).flip_map[SPINE_DIMENSIONS]
        assert entries == {dims["flipnest.region"]: b_batch, dims["flipnest.owner"]: a_batch}
        default_id = declared("tap.playground").id
        assert default_id in self._ids(nid)
        assert default_id not in entries

    def test_two_configurations_of_one_collector_are_two_sources(self, dims: dict[str, str]) -> None:
        # One collector, two configurations: the second's omission does not remove the first's key,
        # and its own key it does remove (req-grift-yield rule 1 with nested FLIP rule 12).
        nid = str(uuid.uuid4())
        _import("scan@team-a", [_node(nid, {}, {"flipnest.region": "eu"})])
        _import("scan@team-b", [_node(nid, {}, {"flipnest.owner": "ops"})])
        _import("scan@team-b", [_node(nid, {}, {})])
        stored = self._ids(nid)
        assert stored[dims["flipnest.region"]]["v"] == "eu"
        assert dims["flipnest.owner"] not in stored

    def test_defaults_are_no_writers(self, dims: dict[str, str]) -> None:
        # The `nodes` part of -17: `{}` leaves the type's default in place.
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        _import("b", [_node(nid, {}, {})])
        stored = self._ids(nid)
        default_id = declared("tap.playground").id
        assert stored[default_id]["src"] == "default"
        assert dims["flipnest.region"] not in stored

    def test_a_default_never_overrides_another_sources_value(self, dims: dict[str, str]) -> None:
        # Source a overrides the type's default; b's envelope leaves the key out. The default in the
        # settled map is no writer's, so a's value and entry survive (review round 2). When a itself
        # leaves it out, the default comes back.
        nid = str(uuid.uuid4())
        default_id = declared("tap.playground").id
        _import("a", [_node(nid, {}, {"tap.playground": "other"})])
        a_entry = _row(nid).flip_map[SPINE_DIMENSIONS][default_id]
        _import("b", [_node(nid, {}, {})])
        stored = self._ids(nid)
        assert (stored[default_id]["v"], stored[default_id]["src"]) == ("other", "declared")
        assert _row(nid).flip_map[SPINE_DIMENSIONS][default_id] == a_entry
        _import("a", [_node(nid, {}, {})])
        stored = self._ids(nid)
        assert (stored[default_id]["v"], stored[default_id]["src"]) == ("gridkin", "default")

    def test_a_null_dimension_is_refused_in_nodes(self, dims: dict[str, str]) -> None:
        # The `nodes` part of -18.
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        result = _refused("b", [_node(nid, {"kind": "moved"}, {"flipnest.region": None})])
        assert "dimension_null_refused" in _codes(result)
        assert _row(nid).kind == ""
        assert self._ids(nid)[dims["flipnest.region"]]["v"] == "eu"

    def test_a_null_map_is_refused_in_nodes(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu"})])
        document = _doc(str(uuid.uuid4()), [_node(nid, {"kind": "moved"})])
        document["batches"][0]["nodes"][0]["entity"]["dimensions"] = None
        with _as("b"):
            result = grift_import(document)
        assert not result.success
        assert "dimension_null_refused" in _codes(result)
        assert _row(nid).kind == ""

    def test_a_key_with_no_entry_is_kept_and_a_carried_one_taken(self, dims: dict[str, str]) -> None:
        # Rule 13: no key is removed for having no entry. A row whose keys lost their entries (as
        # before rule 12, until the migration owns them) keeps them under any writer's omission.
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, {"flipnest.region": "eu", "flipnest.owner": "ops"})])
        row = _row(nid)
        row.flip_map.pop(SPINE_DIMENSIONS)
        PgNode.objects.filter(pk=row.pk).update(flip_map=row.flip_map)

        second = _import("a", [_node(nid, {}, {"flipnest.region": "eu"})])
        stored = self._ids(nid)
        assert stored[dims["flipnest.owner"]]["v"] == "ops"
        assert _row(nid).flip_map[SPINE_DIMENSIONS] == {dims["flipnest.region"]: second}


def _sourceless_batch() -> str:
    """A batch that recorded no source: opened with no collector run, no actor and no bound user."""
    from tap_grid.batch import create_batch
    from tap_grid.models import Batch
    from tap_grid.write_guard import unguarded_write

    # Opening one through the write gate always records the acting user, so the recorded identity
    # is set to the one a write with no run and no user records (test_write_identity pins that).
    batch = create_batch(source="flipnest.sourceless")
    with unguarded_write():
        Batch.objects.filter(pk=batch.pk).update(**{"write_identity": {"kind": "none"}})
    return str(batch.entity_id)


@pytest.mark.django_db
class TestNoUnownedData:
    """Rule 13 refuses a write whose batch recorded no source.

    No service write reaches such a batch: every write names an actor, and a batch opened with no
    source is joined only by a write with none (req-grift-yield rule 1), so the join is refused first
    (the test after this class). The other tests set the join rule aside to show rule 13 refusing on its own, so
    the refusal holds if a later path ever joins one.
    """

    @pytest.fixture(autouse=True)
    def _join_rule_set_aside(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("tap_grid.write_identity.assert_may_join", lambda *args, **kwargs: None)

    @pytest.mark.spec("req-grid-flip-nested-20")
    def test_a_sourceless_write_of_a_tracked_key_is_refused(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        result = replace_node(
            uuid.UUID(nid), {"name": "n", "tags": {"x": 2}},
            caller_context=CallerContext(batch_id=_sourceless_batch()), absent="keep",
        )
        assert not result.success
        assert [error.code for error in result.errors] == ["sourceless_write_refused"]
        row = _row(nid)
        assert row.tags == {"a": 1}
        assert "x" not in row.flip_map["tags"]

    def test_a_sourceless_write_of_a_dimension_is_refused(self, dims: dict[str, str]) -> None:
        result = write_batch(
            [
                WriteOperation(
                    verb="create_node", type_slug=_TYPE, payload={"name": "n"},
                    dimensions={"flipnest.region": "eu"},
                )
            ],
            caller_context=CallerContext(batch_id=_sourceless_batch()),
        )
        assert not result.success
        assert "sourceless_write_refused" in str(result.errors) + str([r.errors for r in result.results])

    def test_a_sourceless_write_with_no_ownable_key_is_accepted(self) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"kind": "up"})])
        result = replace_node(
            uuid.UUID(nid), {"name": "n", "kind": "down"},
            caller_context=CallerContext(batch_id=_sourceless_batch()), absent="keep",
        )
        assert result.success, result.errors
        assert _row(nid).kind == "down"


@pytest.mark.django_db
def test_no_service_write_reaches_a_batch_that_recorded_no_source(tracked: None) -> None:
    """The join rule refuses first: a write names an actor, and the batch was opened with none."""
    from tap_grid.exceptions import CodedServiceValidationError

    nid = str(uuid.uuid4())
    _import("b", [_node(nid, {"tags": {"a": 1}})])
    with pytest.raises(CodedServiceValidationError, match="cannot land in it") as refused:
        replace_node(
            uuid.UUID(nid), {"name": "n", "tags": {"x": 2}},
            caller_context=CallerContext(batch_id=_sourceless_batch()), absent="keep",
        )
    assert refused.value.code == "batch_identity_mismatch"
    assert _row(nid).tags == {"a": 1}



def _yield(entity_id: str, field: str, key: str) -> str:
    """Rewrite one per-key entry in rule 10's yielded form, as `on_other_source: yield` will write it.
    Returns the batch the entry names."""
    from tap_grid.write_guard import unguarded_write

    row = _row(entity_id)
    flip_map = dict(row.flip_map)
    entries = dict(flip_map[field])
    batch = str(entries[key])
    entries[key] = {"batch": batch, "yielded": True}
    flip_map[field] = entries
    with unguarded_write():
        PgNode.objects.filter(pk=row.pk).update(flip_map=flip_map)
    return batch


def _observe_metadata(batch_id: str, entity_id: str) -> Any:
    from tap_grid.models import BatchEvent

    event = BatchEvent.objects.get(batch__entity_id=batch_id, entity_id=entity_id, event_type="observe")
    return event.metadata


@pytest.mark.spec("req-grid-flip-nested-22")
@pytest.mark.django_db
class TestAConfirmingWriteTakesAYieldedEntry:
    """req-grift-yield rules 7 and 8: a different source sending the same value takes a yielded entry,
    in a provenance-only write. Until `on_other_source: yield` lands, no write produces a yielded
    entry, so these tests write one by hand."""

    def test_a_different_source_takes_a_yielded_key_without_a_revision(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1, "k": 2}})])
        yielded = _yield(nid, "tags", "a")
        before = _row(nid)
        version, history = before.entity.version, before.history.count()

        confirming = _import("a", [_node(nid, {"tags": {"a": 1, "k": 2}})])
        row = _row(nid)
        assert row.tags == {"a": 1, "k": 2}
        assert row.flip_map["tags"]["a"] == confirming  # moved, and no longer yielded
        assert row.flip_map["tags"]["k"] == before.flip_map["tags"]["k"]  # a plain entry never moves
        assert (row.entity.version, row.history.count()) == (version, history)  # no revision, no history
        assert _observe_metadata(confirming, nid)["flip_transfers"] == [
            {"field": "tags", "key": "a", "from": {"batch": yielded, "yielded": True}, "to": confirming}
        ]

    def test_the_source_that_yielded_keeps_its_yielded_entry(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        yielded = _yield(nid, "tags", "a")
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        assert _row(nid).flip_map["tags"]["a"] == {"batch": yielded, "yielded": True}

    def test_the_new_owner_drops_the_key_it_took_by_omitting_it(self, tracked: None) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        _yield(nid, "tags", "a")
        _import("a", [_node(nid, {"tags": {"a": 1}})])
        _import("a", [_node(nid, {"tags": {}})])
        row = _row(nid)
        assert row.tags == {}
        assert "a" not in row.flip_map["tags"]

    def test_a_different_source_takes_a_yielded_dimension(self, dims: dict[str, str]) -> None:
        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {}, dimensions={"flipnest.region": "eu"})])
        [key] = list(_row(nid).flip_map["spine_dimensions"])
        yielded = _yield(nid, "spine_dimensions", key)

        confirming = _import("a", [_node(nid, {}, dimensions={"flipnest.region": "eu"})])
        row = _row(nid)
        assert row.flip_map["spine_dimensions"][key] == confirming
        assert _observe_metadata(confirming, nid)["flip_transfers"] == [
            {"field": "spine_dimensions", "key": key, "from": {"batch": yielded, "yielded": True}, "to": confirming}
        ]


@pytest.mark.django_db
def test_the_identities_cache_is_never_shared_between_contexts() -> None:
    # A lookup where no context set the cache, with no writing batch, fills that context's own
    # cache, never the variable's default, which every context shares (review round 2).
    import contextvars

    batch_id = str(uuid.uuid4())
    contextvars.Context().run(flip_keys.identities, [batch_id], writing_batch=None)
    assert contextvars.Context().run(flip_keys._IDENTITIES.get) is None


@pytest.mark.django_db
class TestReviewRoundThree:
    """Two defects round 3 of the AI review of PR# 2166 - tap found, each pinned here."""

    @pytest.mark.spec("req-grid-flip-nested-14")
    def test_a_re_imported_edge_takes_its_changed_dimension_and_entry(self, dims: dict[str, str]) -> None:
        """Finding 2: replace_edge carried no spine intent, so an existing edge never took a changed dimension."""
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

        def edge(dimensions: dict[str, Any]) -> dict[str, Any]:
            body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE, "properties": {}}
            return {"entity": {"entity_id": eid, "entity_type": "edge", "dimensions": dimensions}, "edge": body}

        nodes = [_node(a, {"name": "a"}), _node(b, {"name": "b"})]
        _import("b", nodes, [edge({"flipnest.region": "eu"})])
        moved = _import("b", nodes, [edge({"flipnest.region": "apac"})])
        region = dims["flipnest.region"]
        row = Edge.objects.get(entity_id=uuid.UUID(eid))
        assert Entity.objects.get(pk=uuid.UUID(eid)).dimensions[region]["v"] == "apac"
        assert row.flip_map["spine_dimensions"][region] == moved

        version, history = row.entity.version, row.history.count()
        _import("b", nodes, [edge({"flipnest.region": "apac"})])
        again = Edge.objects.get(entity_id=uuid.UUID(eid))
        assert (again.entity.version, again.history.count()) == (version, history)  # unchanged: no revision

    @pytest.mark.spec("req-grid-flip-nested-17")
    def test_an_identical_re_import_over_a_kept_ownerless_key_writes_no_revision(self, tracked: None) -> None:
        """Finding 3: a kept key with no entry read as first asserted on every identical keep-absent write."""
        from tap_grid.write_guard import unguarded_write

        nid = str(uuid.uuid4())
        _import("b", [_node(nid, {"tags": {"a": 1, "k": 2}})])
        row = _row(nid)
        flip_map = dict(row.flip_map)
        flip_map["tags"] = {key: entry for key, entry in flip_map["tags"].items() if key != "k"}  # no writer's
        with unguarded_write():
            PgNode.objects.filter(pk=row.pk).update(flip_map=flip_map)

        _import("b", [_node(nid, {"tags": {"a": 1}})])
        settled = _row(nid)
        version, history = settled.entity.version, settled.history.count()
        _import("b", [_node(nid, {"tags": {"a": 1}})])
        after = _row(nid)
        assert after.tags == {"a": 1, "k": 2}
        assert "k" not in after.flip_map["tags"]  # never stamped as b's
        assert (after.entity.version, after.history.count()) == (version, history)
