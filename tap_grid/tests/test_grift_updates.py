"""The `updates` write section: partial records written to rows that may already exist (Issue# 1173 - tap).

Specs: ``req-grift-write-sections`` and ``req-grift-partial-update`` in ``tap_grid/specs/spec-grift-v0.md``.
Overwrite only: ``on_other_source: yield`` (``req-grift-yield``) and the `inserts` and `replaces`
sections are not built, so the schema admits `updates` with `on_other_source: overwrite` alone.

Two sources are two collector runs (``req-grift-yield`` rule 1), as in ``test_flip_nested``, whose
helpers and fixtures this reuses. The neutral grid_fixtures PgNode requires `name`; its `tags` is a
JSON object, tracked per key where a test opts it in.
"""

from __future__ import annotations

import copy
import uuid
from typing import Any, cast

import pytest
from tap_plugin.grid_fixtures.models.pg_node import PgNode

from tap_grid import edge_identity
from tap_grid.dimension_names import declared
from tap_grid.edge_identity_shape import Discriminator, EdgeIdentity
from tap_grid.flip_keys import SPINE_DIMENSIONS
from tap_grid.grift import grift_import
from tap_grid.grift import importer as grift_importer
from tap_grid.grift.upgrade import build_header
from tap_grid.models import Edge, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import delete_node, write_batch
from tap_grid.tests.test_flip_nested import _as, _node, _row, dims, tracked  # noqa: F401 - fixtures used by name
from tap_web.models import Panel

_TYPE = "grid_fixtures__node"
_EDGE = "SCHEMA_LINK__grid_fixtures"

WS = {n: pytest.mark.spec(f"req-grift-write-sections-{n}") for n in range(1, 7)}
PU = {n: pytest.mark.spec(f"req-grift-partial-update-{n}") for n in range(1, 20)}


def _section(
    nodes: list[dict[str, Any]] | None = None,
    edges: list[dict[str, Any]] | None = None,
    *,
    on_missing: str = "error",
) -> dict[str, Any]:
    return {"on_missing": on_missing, "on_other_source": "overwrite", "nodes": nodes or [], "edges": edges or []}


def _doc(
    batch_id: str,
    nodes: list[dict[str, Any]] | None = None,
    edges: list[dict[str, Any]] | None = None,
    *,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    container: dict[str, Any] = {
        "batch_entity": {"entity_id": batch_id, "entity_type": "batch", "name": "b", "dimensions": {}},
        "batch_node": {"name": "b", "description": "", "description_json": None, "source": "t", "metadata": {}},
        "nodes": nodes or [],
        "edges": edges or [],
    }
    if updates is not None:
        container["updates"] = updates
    document: dict[str, Any] = {"metadata": {}, "_reserved": {}, "batches": [container]}
    document["metadata"] = build_header(document, unversioned=True)
    return document


def _update(entity_id: str, node: dict[str, Any], dimensions: Any = None, *, remove: Any = None) -> dict[str, Any]:
    """An `updates` node record: only what it carries, no required field added."""
    record: dict[str, Any] = {
        "entity": {
            "entity_id": entity_id,
            "entity_type": _TYPE,
            "dimensions": {} if dimensions is None else dimensions,
        },
        "node": node,
    }
    if remove is not None:
        record["remove"] = remove
    return record


def _run(source: str | None, document: dict[str, Any]) -> Any:
    with _as(source):
        return grift_import(document)


def _ok(source: str | None, **parts: Any) -> str:
    batch_id = str(uuid.uuid4())
    result = _run(source, _doc(batch_id, **parts))
    assert result.success, result.errors
    return batch_id


def _refused(source: str | None, **parts: Any) -> Any:
    result = _run(source, _doc(str(uuid.uuid4()), **parts))
    assert not result.success
    return result


def _codes(result: Any) -> set[str]:
    return {issue.code for issue in result.errors}


def _messages(result: Any) -> str:
    return " ".join(issue.message for issue in result.errors)


def _seed(source: str | None = "a", **node: Any) -> tuple[str, str]:
    """A PgNode written through `nodes`, and the batch that wrote it."""
    nid = str(uuid.uuid4())
    batch = _ok(source, nodes=[_node(nid, {"name": "n", **node})])
    return nid, batch


def _stored_dims(nid: str) -> dict[str, Any]:
    return dict(Entity.objects.get(pk=uuid.UUID(nid)).dimensions)


# ---------------------------------------------------------------------------
# req-grift-write-sections
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSections:
    @WS[1]
    def test_the_schema_admits_updates_with_its_knobs_and_nothing_else(self) -> None:
        nid, _ = _seed(kind="k")
        assert _ok("a", updates=_section([_update(nid, {"kind": "k2"})]))
        assert _row(nid).kind == "k2"
        # Every member is required: the schema applies no default.
        missing_knob = _section([_update(nid, {"kind": "k3"})])
        del missing_knob["on_missing"]
        assert "schema_validation_failed" in _codes(_refused("a", updates=missing_knob))
        missing_list = _section([_update(nid, {"kind": "k3"})])
        del missing_list["edges"]
        assert "schema_validation_failed" in _codes(_refused("a", updates=missing_list))
        # Overwrite only until yield is built; any other key, in the section or the record, is refused.
        assert "schema_validation_failed" in _codes(
            _refused("a", updates={**_section([_update(nid, {"kind": "k3"})]), "on_other_source": "yield"})
        )
        assert "schema_validation_failed" in _codes(
            _refused("a", updates={**_section([_update(nid, {"kind": "k3"})]), "extra": 1})
        )
        retiring = {**_update(nid, {"kind": "k3"}), "retirement": {}}
        assert "schema_validation_failed" in _codes(_refused("a", updates=_section([retiring])))
        # `remove` is an `updates` record's alone.
        with_remove = {**_node(nid, {"name": "n"}), "remove": [["description"]]}
        assert "schema_validation_failed" in _codes(_refused("a", nodes=[with_remove]))
        assert _row(nid).kind == "k2"

    @WS[2]
    def test_one_entity_in_two_sections_is_refused(self) -> None:
        nid, _ = _seed(kind="k")
        result = _refused(
            "a", nodes=[_node(nid, {"name": "n", "kind": "a"})], updates=_section([_update(nid, {"kind": "b"})])
        )
        assert "duplicate_entity_id" in _codes(result)
        assert _row(nid).kind == "k"

    @WS[5]
    def test_a_tombstoned_target_is_refused_by_id(self) -> None:
        nid, _ = _seed(kind="k")
        with _as("a"):
            assert delete_node(nid).success
        for on_missing in ("error", "ignore", "create"):
            result = _refused("a", updates=_section([_update(nid, {"kind": "x"})], on_missing=on_missing))
            assert _codes(result) == {"entity_tombstoned"}, on_missing
        assert PgNode.all_objects.get(entity_id=uuid.UUID(nid)).kind == "k"

    @WS[6]
    def test_the_identity_locks_cover_updates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        slug = f"updates-lock-{uuid.uuid4().hex[:8]}"
        panel = {
            "entity": {"ref": "it", "entity_type": "panel", "name": "P", "dimensions": {"tap.graph": "web"}},
            "node": {"name": "P", "slug": slug, "description": "", "view": "tap_web/panel_error.html", "config": {}},
        }
        assert _run("a", _doc(str(uuid.uuid4()), nodes=[copy.deepcopy(panel)])).success
        taken: list[list[str]] = []
        real = grift_importer._take_identity_locks

        def record(keys: Any) -> None:
            keys = list(keys)
            taken.append(keys)
            real(keys)

        monkeypatch.setattr(grift_importer, "_take_identity_locks", record)
        update = {"entity": panel["entity"], "node": {"slug": slug, "description": "updated"}}
        result = _run("a", _doc(str(uuid.uuid4()), updates=_section([update])))
        assert result.success, result.errors
        assert taken and len(taken[0]) == 1  # the update's keyed node, locked before any write
        assert Panel.objects.get(slug=slug).description == "updated"

    @WS[1]
    def test_the_callers_document_is_never_rewritten(self) -> None:
        # Preflight folds `updates` into the batch on a copy, as the ref pass does with refs.
        nid, _ = _seed(kind="k")
        document = _doc(str(uuid.uuid4()), updates=_section([_update(nid, {"kind": "k2"})]))
        sent = copy.deepcopy(document)
        assert _run("a", document).success
        assert document == sent

    def test_the_result_counts_each_section_by_outcome(self) -> None:
        # req-grift-write-sections rule 12, which has no ACID of its own.
        changed, _ = _seed(kind="k")
        same, _ = _seed(kind="k")
        created = str(uuid.uuid4())
        updates = _section(
            [
                _update(changed, {"kind": "k2"}),
                _update(same, {"kind": "k"}),
                _update(created, {"name": "made", "kind": "k"}),
            ],
            on_missing="create",
        )
        result = _run("a", _doc(str(uuid.uuid4()), updates=updates))
        assert result.success, result.errors
        assert result.imported_batches[0].section_counts == {
            "updates": {"created": 1, "written": 1, "unchanged": 1, "skipped": 0}
        }
        missing = str(uuid.uuid4())
        result = _run(
            "a", _doc(str(uuid.uuid4()), updates=_section([_update(missing, {"kind": "k"})], on_missing="ignore"))
        )
        assert result.success, result.errors
        assert result.imported_batches[0].section_counts["updates"]["skipped"] == 1
        assert [w.code for w in result.warnings] == ["update_target_skipped"]


# ---------------------------------------------------------------------------
# req-grift-partial-update
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPartialUpdate:
    @PU[1]
    def test_no_required_field_is_resent(self) -> None:
        nid, first = _seed(name="kept", kind="k")
        _ok("b", updates=_section([_update(nid, {"description": "added"})]))
        row = _row(nid)
        assert (row.name, row.kind, row.description) == ("kept", "k", "added")
        assert row.flip_map["name"] == first
        assert row.flip_map["kind"] == first

    @PU[2]
    def test_the_missing_target_policy(self) -> None:
        missing = str(uuid.uuid4())
        ignored = _run(
            "a", _doc(str(uuid.uuid4()), updates=_section([_update(missing, {"kind": "k"})], on_missing="ignore"))
        )
        assert ignored.success and [w.code for w in ignored.warnings] == ["update_target_skipped"]
        assert not Entity.objects.filter(pk=uuid.UUID(missing)).exists()
        warned = _run(
            "a", _doc(str(uuid.uuid4()), updates=_section([_update(missing, {"kind": "k"})], on_missing="warn"))
        )
        assert warned.success and [w.code for w in warned.warnings] == ["update_target_missing_warned"]
        error = _refused("a", updates=_section([_update(missing, {"kind": "k"})], on_missing="error"))
        assert _codes(error) == {"update_target_missing"}
        lacking = _refused("a", updates=_section([_update(missing, {"kind": "k"})], on_missing="create"))
        assert "name" in _messages(lacking)
        assert not Entity.objects.filter(pk=uuid.UUID(missing)).exists()
        _ok("a", updates=_section([_update(missing, {"name": "made", "kind": "k"})], on_missing="create"))
        assert _row(missing).name == "made"

    @PU[3]
    def test_null_on_a_required_field_is_refused(self) -> None:
        nid, _ = _seed(name="kept")
        result = _refused("a", updates=_section([_update(nid, {"name": None})]))
        assert _codes(result) == {"required_field_null_refused"}
        assert "name" in _messages(result)
        assert _row(nid).name == "kept"

    @PU[4]
    def test_edge_properties_are_written_by_key(self) -> None:
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE}
        envelope = {"entity_id": eid, "entity_type": "edge", "dimensions": {}}
        first = _ok(
            "a",
            nodes=[_node(a, {"name": "a"}), _node(b, {"name": "b"})],
            edges=[{"entity": envelope, "edge": {**body, "properties": {"a": 1, "b": 2}}}],
        )
        second = _ok("b", updates=_section(edges=[{"entity": envelope, "edge": {**body, "properties": {"b": 3}}}]))
        row = Edge.objects.get(entity_id=uuid.UUID(eid))
        assert row.properties == {"a": 1, "b": 3}
        assert row.flip_map["properties"] == {"a": first, "b": second}

    @PU[5]
    def test_an_update_never_changes_the_edges_identity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE}
        envelope = {"entity_id": eid, "entity_type": "edge", "dimensions": {}}
        _ok(
            "a",
            nodes=[_node(a, {"name": "a"}), _node(b, {"name": "b"})],
            edges=[{"entity": envelope, "edge": {**body, "properties": {"scope": "x", "n": 1}}}],
        )
        # The type declares `scope` as a discriminator from here on.
        real = edge_identity.get_edge_identity
        scoped = EdgeIdentity(discriminators=(Discriminator(path="scope", description="the scope"),))
        monkeypatch.setattr(
            edge_identity,
            "get_edge_identity",
            lambda slug: scoped if slug == _EDGE else real(slug),
        )
        result = _refused(
            "a", updates=_section(edges=[{"entity": envelope, "edge": {**body, "properties": {"scope": "y"}}}])
        )
        assert _codes(result) == {"edge_identity_change_refused"}
        assert "scope" in _messages(result)
        _ok("a", updates=_section(edges=[{"entity": envelope, "edge": {**body, "properties": {"scope": "x", "n": 2}}}]))
        assert Edge.objects.get(entity_id=uuid.UUID(eid)).properties == {"scope": "x", "n": 2}

    @PU[6]
    def test_null_asserts_and_remove_releases(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nid, _ = _seed(description="d", kind="k")
        asserting = _ok("b", updates=_section([_update(nid, {"observed_at": None})]))
        row = _row(nid)
        assert row.observed_at is None and row.flip_map["observed_at"] == asserting
        _ok("b", updates=_section([_update(nid, {}, remove=[["description"]])]))
        row = _row(nid)
        assert row.description == "" and "description" not in row.flip_map
        for paths, carried in (([["kind"]], {"kind": "x"}), ([["name"]], {}), ([["kind"]], {})):
            if paths == [["kind"]] and not carried:
                monkeypatch.setattr(PgNode, "NATURAL_KEY", ("kind",))
            result = _refused("b", updates=_section([_update(nid, carried, remove=paths)]))
            assert _codes(result) == {"remove_path_refused"}, paths
            assert paths[0][0] in _messages(result)
        assert _row(nid).kind == "k"

    @PU[11]
    @pytest.mark.usefixtures("tracked")
    def test_overwrite_whole_remove_resets_a_tracked_field(self) -> None:
        nid, _ = _seed(source="a", tags={"a": 1})
        _ok("b", updates=_section([_update(nid, {"tags": {"b": 2}})]))
        assert set(_row(nid).flip_map["tags"]) == {"a", "b"}
        _ok("a", updates=_section([_update(nid, {}, remove=[["tags"]])]))
        row = _row(nid)
        assert row.tags == {}
        assert "tags" not in row.flip_map

    @PU[12]
    @pytest.mark.usefixtures("tracked")
    def test_overwrite_whole_null_on_a_nullable_tracked_field_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        nid, _ = _seed(source="a", tags={"a": 1})
        _ok("b", updates=_section([_update(nid, {"tags": {"b": 2}})]))
        schema = copy.deepcopy(PgNode.SERVICE_CRUD_SCHEMA)
        schema["replace"]["properties"]["tags"] = {"type": ["object", "null"]}
        monkeypatch.setattr(PgNode, "SERVICE_CRUD_SCHEMA", schema)
        before = _row(nid).flip_map["tags"]
        result = _refused("a", updates=_section([_update(nid, {"tags": None})]))
        assert _codes(result) == {"tracked_field_whole_null_refused"}
        assert "per key" in _messages(result)
        assert (_row(nid).tags, _row(nid).flip_map["tags"]) == ({"a": 1, "b": 2}, before)

    @PU[16]
    @pytest.mark.usefixtures("tracked")
    def test_overwrite_whole_null_on_a_non_nullable_tracked_field_is_refused(self) -> None:
        nid, _ = _seed(source="a", tags={"a": 1})
        _ok("b", updates=_section([_update(nid, {"tags": {"b": 2}})]))
        before = _row(nid).flip_map["tags"]
        result = _refused("a", updates=_section([_update(nid, {"tags": None})]))
        assert _codes(result) == {"tracked_field_whole_null_refused"}
        assert (_row(nid).tags, _row(nid).flip_map["tags"]) == ({"a": 1, "b": 2}, before)

    @PU[17]
    def test_an_update_adds_a_dimension_and_keeps_the_rest(self, dims: dict[str, str]) -> None:  # noqa: F811 - the fixture imported above
        nid = str(uuid.uuid4())
        b_batch = _ok("b", nodes=[_node(nid, {}, {"flipnest.region": "eu"})])
        a_batch = _ok("a", updates=_section([_update(nid, {}, {"flipnest.owner": "ops"})]))
        stored = _stored_dims(nid)
        assert stored[dims["flipnest.region"]]["v"] == "eu"
        assert stored[dims["flipnest.owner"]]["v"] == "ops"
        entries = _row(nid).flip_map[SPINE_DIMENSIONS]
        assert entries == {dims["flipnest.region"]: b_batch, dims["flipnest.owner"]: a_batch}

    @PU[18]
    def test_a_dimension_is_removed_by_name(self, dims: dict[str, str]) -> None:  # noqa: F811 - the fixture imported above
        nid = str(uuid.uuid4())
        b_batch = _ok("b", nodes=[_node(nid, {}, {"flipnest.region": "eu"})])
        _ok("a", updates=_section([_update(nid, {}, {"flipnest.owner": "ops"})]))
        _ok("a", updates=_section([_update(nid, {}, remove=[["entity", "dimensions", "flipnest.owner"]])]))
        stored = _stored_dims(nid)
        assert dims["flipnest.owner"] not in stored
        assert stored[dims["flipnest.region"]]["v"] == "eu"
        assert _row(nid).flip_map[SPINE_DIMENSIONS] == {dims["flipnest.region"]: b_batch}
        for path, carried in (
            (["entity", "dimensions", "tap.playground"], {}),  # stored `src: default`
            (["entity", "dimensions", "tap.time"], {}),  # kept by the grid
            (["entity", "dimensions", "flipnest.region"], {"flipnest.region": "us"}),  # also carried
            (["tags", "a", "b"], {}),  # not a dimension path
        ):
            result = _refused("a", updates=_section([_update(nid, {}, carried, remove=[path])]))
            assert _codes(result) == {"remove_path_refused"}, path
            assert path[-1] in _messages(result) or "three-segment" in _messages(result)
        assert _stored_dims(nid) == stored

    @PU[19]
    def test_releasing_an_override_restores_the_default(self) -> None:
        nid, _ = _seed()
        default_id = declared("tap.playground").id
        _ok("a", updates=_section([_update(nid, {}, {"tap.playground": "other"})]))
        stored = _stored_dims(nid)
        assert (stored[default_id]["v"], stored[default_id]["src"]) == ("other", "declared")
        assert default_id in _row(nid).flip_map[SPINE_DIMENSIONS]
        _ok("a", updates=_section([_update(nid, {}, remove=[["entity", "dimensions", "tap.playground"]])]))
        stored = _stored_dims(nid)
        assert (stored[default_id]["v"], stored[default_id]["src"]) == ("gridkin", "default")
        assert default_id not in _row(nid).flip_map.get(SPINE_DIMENSIONS, {})

    @pytest.mark.usefixtures("tracked")
    def test_a_key_of_a_tracked_field_is_removed_with_its_entry(self) -> None:
        # Rule 9: `["tags", "<key>"]` releases one key, whoever owns it under overwrite, and leaves the rest.
        nid, first = _seed(source="a", tags={"a": 1})
        _ok("b", updates=_section([_update(nid, {"tags": {"b": 2}})]))
        _ok("b", updates=_section([_update(nid, {}, remove=[["tags", "a"]])]))
        row = _row(nid)
        assert row.tags == {"b": 2}
        assert set(row.flip_map["tags"]) == {"b"}
        assert first not in row.flip_map["tags"].values()


# ---------------------------------------------------------------------------
# Issue# 2183 - tap: a per-key field's default is no writer's
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPerKeyDefaults:
    @pytest.mark.usefixtures("tracked")
    def test_a_full_replace_leaves_a_restored_default_unowned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(PgNode._meta.get_field("tags"), "default", lambda: {"d": 1})
        nid, _ = _seed(source="a", tags={"x": 1})
        with _as("a"):
            result = write_batch([WriteOperation(verb="replace_node", target=nid, payload={"name": "n"})])
        assert result.success, result.errors
        row = _row(nid)
        assert row.tags == {"d": 1}
        assert "d" not in (row.flip_map.get("tags") or {})

    @pytest.mark.usefixtures("tracked")
    def test_an_empty_object_is_not_asserted_on_every_write(self) -> None:
        nid, _ = _seed(source="a")
        row = cast(Any, _row(nid))
        version, history = row.entity.version, row.history.count()
        _ok("a", nodes=[_node(nid, {"name": "n", "tags": {}})])
        _ok("a", nodes=[_node(nid, {"name": "n", "tags": {}})])
        again = cast(Any, _row(nid))
        assert (again.entity.version, again.history.count()) == (version, history)

    def test_an_edge_with_no_properties_is_not_asserted_on_every_write(self) -> None:
        # An edge's `properties` is always tracked per key (req-grid-flip-nested rule 2), so it takes the
        # per-key check only: an identical re-import of `{}` asserts no key and writes no revision.
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        edge = {
            "entity": {"entity_id": eid, "entity_type": "edge", "dimensions": {}},
            "edge": {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE, "properties": {}},
        }
        _ok("a", nodes=[_node(a, {"name": "a"}), _node(b, {"name": "b"})], edges=[copy.deepcopy(edge)])
        version = Entity.objects.get(pk=uuid.UUID(eid)).version
        _ok("a", edges=[copy.deepcopy(edge)])
        _ok("a", edges=[copy.deepcopy(edge)])
        assert Entity.objects.get(pk=uuid.UUID(eid)).version == version


# ---------------------------------------------------------------------------
# The first consumer's shape: identifying fields only, found by key, missing rows skipped
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestIdentifyingFieldsOnly:
    """A collector that learns of rows another source made sends only what finds them (Issue# 1173 - tap).

    Each record is addressed by its natural key and carries nothing else, under `on_missing: ignore`:
    a row that is there is observed and nothing it holds is touched; a row that is not is skipped and
    reported, and the batch lands.
    """

    @staticmethod
    def _record(slug: str) -> dict[str, Any]:
        return {
            "entity": {"ref": slug, "entity_type": "panel", "dimensions": {}},
            "node": {"slug": slug},
        }

    def test_a_found_row_is_observed_and_a_missing_one_skipped(self) -> None:
        present = f"updates-present-{uuid.uuid4().hex[:8]}"
        absent = f"updates-absent-{uuid.uuid4().hex[:8]}"
        made = {
            "entity": {"ref": "it", "entity_type": "panel", "name": "Kept", "dimensions": {"tap.graph": "web"}},
            "node": {
                "name": "Kept",
                "slug": present,
                "description": "theirs",
                "view": "tap_web/panel_error.html",
                "config": {},
            },
        }
        assert _run("a", _doc(str(uuid.uuid4()), nodes=[made])).success
        before = Panel.objects.get(slug=present)
        result = _run(
            "b",
            _doc(
                str(uuid.uuid4()), updates=_section([self._record(present), self._record(absent)], on_missing="ignore")
            ),
        )
        assert result.success, result.errors
        assert result.imported_batches[0].section_counts == {
            "updates": {"created": 0, "written": 0, "unchanged": 1, "skipped": 1}
        }
        assert [(w.code, absent in w.message or w.path.endswith("nodes[1]")) for w in result.warnings] == [
            ("update_target_skipped", True)
        ]
        after = Panel.objects.get(slug=present)
        assert (after.name, after.description, after.flip_map) == (before.name, before.description, before.flip_map)
        assert not Panel.objects.filter(slug=absent).exists()


# ---------------------------------------------------------------------------
# Review of PR# 2217 - tap, round 1: refusals the spec states, enforced
# ---------------------------------------------------------------------------


def _store_retired_key(nid: str) -> str:
    """A key on the row for a dimension that is no longer declared: a node id stored as the key."""
    from tap_grid.write_guard import unguarded_write

    retired = str(uuid.uuid4())
    row = Entity.objects.get(pk=uuid.UUID(nid))
    with unguarded_write():
        Entity.objects.filter(pk=row.pk).update(dimensions={**row.dimensions, retired: {"v": "old", "src": "declared"}})
    return retired


@pytest.mark.django_db
class TestReviewRoundOne:
    @PU[18]
    def test_only_an_operator_removes_a_retired_dimension(self) -> None:
        nid, _ = _seed()
        retired = _store_retired_key(nid)
        remove = [["entity", "dimensions", retired]]
        result = _refused("a", updates=_section([_update(nid, {}, remove=remove)]))
        assert _codes(result) == {"remove_path_refused"}
        assert "only an operator" in _messages(result)
        assert retired in _stored_dims(nid)
        # No collector run: the batch is the acting user's, an operator's (tap_grid/write_identity.py).
        _ok(None, updates=_section([_update(nid, {}, remove=remove)]))
        assert retired not in _stored_dims(nid)

    @PU[18]
    def test_a_dimension_carried_under_another_spelling_cannot_be_removed(
        self,
        dims: dict[str, str],  # noqa: F811 - the fixture imported above
    ) -> None:
        nid, _ = _seed()
        _ok("a", updates=_section([_update(nid, {}, {"flipnest.owner": "ops"})]))
        for carried, named in (
            ({"flipnest.owner": "dev"}, dims["flipnest.owner"]),
            ({dims["flipnest.owner"]: "dev"}, "flipnest.owner"),
        ):
            result = _refused(
                "a", updates=_section([_update(nid, {}, carried, remove=[["entity", "dimensions", named]])])
            )
            assert _codes(result) == {"remove_path_refused"}, named
            assert "also carried" in _messages(result)
        assert _stored_dims(nid)[dims["flipnest.owner"]]["v"] == "ops"

    @PU[5]
    def test_a_removal_is_judged_on_the_stored_edge_type(self, monkeypatch: pytest.MonkeyPatch) -> None:
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE}
        envelope = {"entity_id": eid, "entity_type": "edge", "dimensions": {}}
        _ok(
            "a",
            nodes=[_node(a, {"name": "a"}), _node(b, {"name": "b"})],
            edges=[{"entity": envelope, "edge": {**body, "properties": {"scope": "x", "n": 1}}}],
        )
        real = edge_identity.get_edge_identity
        scoped = EdgeIdentity(discriminators=(Discriminator(path="scope", description="the scope"),))
        monkeypatch.setattr(edge_identity, "get_edge_identity", lambda slug: scoped if slug == _EDGE else real(slug))
        # The document names a type with no identity; the stored edge's type keys on `scope`.
        other = {**body, "edge_type": "ALT_LINK__grid_fixtures", "properties": {}}
        result = _refused(
            "a", updates=_section(edges=[{"entity": envelope, "edge": other, "remove": [["properties", "scope"]]}])
        )
        assert _codes(result) == {"edge_identity_change_refused"}
        assert Edge.objects.get(entity_id=uuid.UUID(eid)).properties == {"scope": "x", "n": 1}

    @pytest.mark.usefixtures("tracked")
    def test_a_sourceless_replace_that_moves_an_unsent_key_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # req-grid-flip-nested rule 13: a writer with no source owns nothing, so it may not move a stored key
        # either, even one it did not send that a full replace reset to the type's default.
        from tap_grid.flip_keys import SourcelessWriteRefused, stamp_keys

        sourceless = {"kind": "none"}
        with pytest.raises(SourcelessWriteRefused):
            stamp_keys({"k": "b1"}, {"k": 1}, {"k": 2}, "b2", writer=sourceless, carried=[])
        # Unmoved, or moved by a writer with a source: nothing is refused, and the moved key is unowned.
        assert stamp_keys({"k": "b1"}, {"k": 1}, {"k": 1}, "b2", writer=sourceless, carried=[]) == {"k": "b1"}
        assert stamp_keys({"k": "b1"}, {"k": 1}, {"k": 2}, "b2", writer={"kind": "user", "user": "1"}, carried=[]) == {}

    def test_one_query_finds_the_tombstoned_targets(self) -> None:
        live = [_seed()[0] for _ in range(3)]
        _ok("a", updates=_section([_update(nid, {"kind": "k"}) for nid in live]))
        doomed, _ = _seed()
        delete_node(uuid.UUID(doomed))
        result = _refused("a", updates=_section([_update(doomed, {"kind": "k"})]))
        assert _codes(result) == {"entity_tombstoned"}
        filtered = []
        real = Entity.objects.filter

        def counting(*args: Any, **kwargs: Any) -> Any:
            if "deleted_at__isnull" in kwargs and "pk__in" in kwargs:
                filtered.append(kwargs)
            return real(*args, **kwargs)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Entity.objects, "filter", counting)
            _ok("a", updates=_section([_update(nid, {"kind": "k3"}) for nid in live]))
        assert len(filtered) == 1

    def test_a_skipped_dangling_update_edge_is_counted_in_its_section(self) -> None:
        # req-grift-write-sections rule 12, which has no ACID of its own.
        a = _seed()[0]
        eid = str(uuid.uuid4())
        edge = {
            "entity": {"entity_id": eid, "entity_type": "edge", "dimensions": {}},
            "edge": {"from_entity_id": a, "to_entity_id": str(uuid.uuid4()), "edge_type": _EDGE, "properties": {}},
        }
        with _as("a"):
            result = grift_import(
                _doc(str(uuid.uuid4()), updates=_section(edges=[edge], on_missing="create")),
                dangling_edge_mode="permissive",
            )
        assert result.success, result.errors
        assert result.imported_batches[0].section_counts["updates"]["skipped"] == 1


# ---------------------------------------------------------------------------
# Review of PR# 2217 - tap, round 2
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestReviewRoundTwo:
    def test_an_update_target_is_looked_up_only_under_grid_read(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # req-grift-write-sections rule 10, which has no ACID of its own.
        from tap_auth import policy
        from tap_auth.capabilities import READ_CAPABILITY

        nid, _ = _seed(kind="k")
        real_authorize = policy.authorize
        asked: list[str] = []

        def refuse_read(ctx: Any, capability: str, *args: Any, **kwargs: Any) -> Any:
            if capability == READ_CAPABILITY and kwargs.get("operation") == "grift_import_update_targets":
                asked.append(capability)
                raise PermissionError("grid.read refused for this test")
            return real_authorize(ctx, capability, *args, **kwargs)

        monkeypatch.setattr(policy, "authorize", refuse_read)
        # Preflight reads a target's stored type, and the batch looks up whether it exists: neither runs
        # before grid.read is authorised (review of PR# 2217 - tap, rounds 2 and 3).
        for name in ("_run_preflight", "existing_entity_ids"):
            monkeypatch.setattr(
                grift_importer,
                name,
                lambda *args, _name=name, **kwargs: pytest.fail(f"{_name} ran before grid.read was authorised"),
            )
        document = _doc(str(uuid.uuid4()), updates=_section([_update(nid, {"kind": "k2"})]))
        with pytest.raises(PermissionError, match="grid.read refused"):
            _run("a", document)
        assert asked == [READ_CAPABILITY]
        assert _row(nid).kind == "k"

    @PU[2]
    def test_a_created_update_record_is_held_to_the_removal_rules(
        self,
        dims: dict[str, str],  # noqa: F811 - the fixture imported above
    ) -> None:
        for carried, path in (
            ({}, ["entity", "dimensions", str(uuid.uuid4())]),  # names no live dimension
            ({}, ["entity", "dimensions", "tap.time"]),  # kept by the grid
            ({"flipnest.owner": "ops"}, ["entity", "dimensions", dims["flipnest.owner"]]),  # also carried
        ):
            nid = str(uuid.uuid4())
            record = _update(nid, {"name": "made"}, carried, remove=[path])
            result = _refused("a", updates=_section([record], on_missing="create"))
            assert _codes(result) == {"remove_path_refused"}, path
            assert not Entity.objects.filter(pk=uuid.UUID(nid)).exists()
        # A live dimension the new row does not carry is simply not there: the create lands.
        nid = str(uuid.uuid4())
        record = _update(nid, {"name": "made"}, remove=[["entity", "dimensions", "flipnest.region"]])
        _ok("a", updates=_section([record], on_missing="create"))
        assert dims["flipnest.region"] not in _stored_dims(nid)

    def test_a_dangling_update_edge_on_a_tombstone_is_refused(self) -> None:
        # req-grift-write-sections rule 9: a tombstoned target fails the batch even when an endpoint is
        # missing and the import is permissive, which would otherwise skip the edge.
        a, b, eid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        envelope = {"entity_id": eid, "entity_type": "edge", "dimensions": {}}
        body = {"from_entity_id": a, "to_entity_id": b, "edge_type": _EDGE, "properties": {}}
        _ok("a", nodes=[_node(a, {"name": "a"}), _node(b, {"name": "b"})], edges=[{"entity": envelope, "edge": body}])
        from tap_grid.services import delete_edge_by_entity

        assert delete_edge_by_entity(uuid.UUID(eid)).success
        dangling = {**body, "to_entity_id": str(uuid.uuid4())}
        with _as("a"):
            result = grift_import(
                _doc(str(uuid.uuid4()), updates=_section(edges=[{"entity": envelope, "edge": dangling}])),
                dangling_edge_mode="permissive",
            )
        assert not result.success
        assert _codes(result) == {"entity_tombstoned"}
