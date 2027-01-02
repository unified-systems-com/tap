"""A GRIFT entity name over its column's limit is refused at preflight, before any write (Q463, Q466).

The name column is 255 characters. An over-length name used to fail the batch in the database, late and
unnamed. Now the document is refused at the schema phase, naming the entity and its path, and nothing is
written. Edge names are not checked here: that is tap#743, deferred.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any, ClassVar

import pytest
from django.apps import apps
from django.db import connection, models

from tap_grid.grift import grift_import
from tap_grid.models import BaseModel, Batch, BatchEvent, Entity
from tap_grid.registry import _entity_model_registry
from tap_grid.tests.test_grift import (
    _batch_container,
    _batch_entity_id,
    _character_node,
    _minimal_doc,
    _node_entity_id,
    _wields_edge,
)

pytestmark = pytest.mark.django_db

LIMIT = 255


def _snapshot() -> tuple[int, int, int]:
    return Entity.objects.count(), Batch.all_objects.count(), BatchEvent.objects.count()


def _doc_with_node(node: dict[str, Any]) -> str:
    batch_id = _batch_entity_id()
    container = _batch_container(batch_id, nodes=[node])
    return json.dumps(_minimal_doc(batches=[container]))


def _node_with_names(envelope_name: str, payload_name: str) -> dict[str, Any]:
    node = _character_node(_node_entity_id(), name=envelope_name)
    node["node"]["name"] = payload_name
    return node


class TestNameLimit:
    def test_a_node_name_over_the_limit_is_refused_naming_the_entity_and_path(self) -> None:
        over = "x" * (LIMIT + 1)
        node = _node_with_names(over, over)
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert node["entity"]["entity_id"] in error.message
        assert f"{LIMIT}" in error.message and f"{LIMIT + 1} characters" in error.message
        assert error.path.endswith(".name"), error.path
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"

    def test_an_edge_name_over_the_limit_is_not_refused_by_this_check(self) -> None:
        """Node names only. Edge names are the edge-name design, deferred to the housekeeping epic
        (tap#743), so this preflight must not name an edge: whatever the write does with it is
        tap#743's concern, not this check's."""
        # Edges are not refused by the name-limit check (node-only, Q466; edge-name design is tap#743).
        over = "x" * (LIMIT + 1)
        a, b = _node_entity_id(), _node_entity_id()
        edge_id = _node_entity_id()
        edge = _wields_edge(edge_id, a, b)
        edge["entity"]["name"] = over
        batch_id = _batch_entity_id()
        container = _batch_container(
            batch_id, nodes=[_character_node(a, "Frodo"), _character_node(b, "Sam")], edges=[edge]
        )
        result = grift_import(json.dumps(_minimal_doc(batches=[container])))
        schema_refusals = [e for e in result.errors if e.phase == "schema"]
        assert not any(edge_id in e.message for e in schema_refusals), result.errors

    @pytest.mark.parametrize("length", [LIMIT - 1, LIMIT])
    def test_a_name_at_or_under_the_limit_still_imports(self, length: int) -> None:
        name = "x" * length
        result = grift_import(_doc_with_node(_node_with_names(name, name)))
        assert result.success, result.errors
        assert Entity.objects.filter(name=name).exists()

    def test_an_oversized_payload_name_is_refused_when_the_envelope_omits_its_name(self) -> None:
        """The name the writer stores is the payload's name. An envelope that omits its name must not
        let an over-length payload name through preflight (a preflight gap, not a database backstop)."""
        over = "x" * (LIMIT + 1)
        node = _character_node(_node_entity_id(), name="Frodo")
        del node["entity"]["name"]
        node["node"]["name"] = over
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert node["entity"]["entity_id"] in error.message
        assert f"{LIMIT + 1} characters" in error.message
        assert error.path.endswith(".name"), error.path
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"

    def test_a_padded_payload_name_behind_a_short_envelope_name_is_refused(self) -> None:
        """The mismatch check compares stripped names, so a short envelope name can sit in front of a
        payload name padded with spaces past the limit. The stored name is the raw payload name."""
        padded = "abc" + " " * (LIMIT + 1 - 3)
        assert len(padded) == LIMIT + 1 and padded.strip() == "abc"
        node = _character_node(_node_entity_id(), name="abc")
        node["node"]["name"] = padded
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert node["entity"]["entity_id"] in error.message
        assert f"{LIMIT + 1} characters" in error.message
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"


# ---------------------------------------------------------------------------
# The stored name is the model's get_name(), not the vendor field it comes from (Q466 follow-up).
#
# A vendor node keeps the vendor's name unbounded in a TextField, and its get_name() cuts that to the
# column's limit. The writer stores get_name() as Entity.name, so a 328-character vendor name is a valid
# node. The preflight must measure what is stored, not the raw field.
# ---------------------------------------------------------------------------


@pytest.fixture
def truncating_vendor_node() -> Iterator[type[BaseModel]]:
    """A node type whose name is an unbounded TextField, registered for this test with its own table."""
    saved = _entity_model_registry.all()
    try:

        class TruncatingVendorNode(BaseModel):
            ENTITY_TYPE: ClassVar[str] = "tap_grid__truncating_vendor_node"
            NATURAL_KEY: ClassVar[tuple[str, ...]] = ("vendor_id",)
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                "vendor_id": {"type": "string", "minLength": 1},
                "name": {"type": "string"},
            }
            CREATE_REQUIRED: ClassVar[list[str]] = ["vendor_id", "name"]
            DISPLAY_LIMIT: ClassVar[int] = LIMIT
            vendor_id = models.CharField(max_length=64)
            name = models.TextField(blank=True, default="")

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = "tap_grid__truncating_vendor_node"

            def get_name(self) -> str:
                return self.name[: self.DISPLAY_LIMIT]

        with connection.schema_editor() as editor:
            editor.create_model(TruncatingVendorNode)
            editor.create_model(TruncatingVendorNode.history.model)
        yield TruncatingVendorNode
    finally:
        apps.all_models["tap_grid"].pop("truncatingvendornode", None)
        apps.all_models["tap_grid"].pop("historicaltruncatingvendornode", None)
        apps.clear_cache()
        _entity_model_registry._reset_for_testing(saved)


def _vendor_node(model: type[BaseModel], entity_id: str, name: str) -> dict[str, Any]:
    """A vendor node whose envelope omits ``entity.name``: the identity check applies only when both are
    declared, and the stored name is the model's get_name() on the payload."""
    return {
        "entity": {"entity_id": entity_id, "entity_type": model.ENTITY_TYPE, "dimensions": {}},
        "node": {"vendor_id": entity_id, "name": name},
    }


class TestStoredNameIsTheModelsGetName:
    def test_a_vendor_name_the_model_truncates_imports_and_stores_the_truncated_name(
        self, truncating_vendor_node: type[BaseModel]
    ) -> None:
        """Create path. The vendor name is 328 characters in its own unbounded column; get_name() cuts the
        stored name to the column's 255. The batch must import, the row keeps the full vendor name, and
        Entity.name holds the cut value."""
        vendor = "v" * (LIMIT + 73)
        node = _vendor_node(truncating_vendor_node, _node_entity_id(), vendor)
        result = grift_import(_doc_with_node(node))
        assert result.success, result.errors
        assert Entity.objects.get(pk=node["entity"]["entity_id"]).name == "v" * LIMIT
        assert len(truncating_vendor_node.objects.get(entity_id=node["entity"]["entity_id"]).name) == LIMIT + 73

    def test_a_replace_of_a_vendor_node_measures_the_cut_name_too(
        self, truncating_vendor_node: type[BaseModel]
    ) -> None:
        """Replace path. A node created short is replaced with a long vendor name. The replace stores
        get_name() on the entity, so the same measurement applies; the short envelope name is unchanged."""
        entity_id = _node_entity_id()
        first = _vendor_node(truncating_vendor_node, entity_id, "Frodo")
        assert grift_import(_doc_with_node(first)).success
        vendor = "w" * (LIMIT + 73)
        replace = _vendor_node(truncating_vendor_node, entity_id, vendor)
        result = grift_import(_doc_with_node(replace))
        assert result.success, result.errors
        assert Entity.objects.get(pk=entity_id).name == "w" * LIMIT

    def test_a_stored_name_over_the_column_limit_is_still_refused_from_an_unbounded_field(
        self, truncating_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If get_name() itself returns more than the column holds, the stored value is over the limit, and
        preflight refuses it whatever field it came from."""
        monkeypatch.setattr(truncating_vendor_node, "DISPLAY_LIMIT", LIMIT + 400)
        node = _vendor_node(truncating_vendor_node, _node_entity_id(), "x" * (LIMIT + 73))
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert node["entity"]["entity_id"] in error.message
        assert f"{LIMIT + 73} characters" in error.message
        assert error.path.endswith(".node.name") or error.path.endswith(".name"), error.path
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"

    def test_an_envelope_name_over_the_limit_is_refused_on_its_own(self) -> None:
        """The envelope name is written to Entity.name as given on replace, so it is measured raw. A declared
        envelope name must equal the payload name (identity sanity), so both carry the long name and the
        envelope is the one refusal for the node."""
        over = "e" * (LIMIT + 1)
        node = _character_node(_node_entity_id(), name=over)
        node["node"]["name"] = (
            over  # declared and equal, so the identity check passes and only the envelope is measured
        )
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert error.path.endswith(".entity.name"), error.path
        assert _snapshot() == before, "the refusal wrote something"


class TestStoredNameIsRefusedWhenUnmeasurable:
    def test_a_computed_name_over_the_limit_is_refused_even_when_the_raw_name_is_short(
        self, truncating_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The writer stores get_name(), which can be built from other fields. A short raw name must not
        let an over-limit computed name through preflight."""
        monkeypatch.setattr(truncating_vendor_node, "get_name", lambda self: "c" * (LIMIT + 1))
        node = _vendor_node(truncating_vendor_node, _node_entity_id(), "short")
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert f"{LIMIT + 1} characters" in error.message
        assert error.path.endswith(".node.name"), error.path
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"

    def test_a_get_name_that_raises_refuses_the_node_naming_the_model_and_the_exception(
        self, truncating_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """If get_name() cannot be computed from the payload, the name the writer would store cannot be
        measured, so the node is refused at schema phase, naming the model, the node and the exception
        type, and nothing is written. It is never let through on the raw name."""

        def broken(self: Any) -> str:
            raise ValueError("no name for this payload")

        monkeypatch.setattr(truncating_vendor_node, "get_name", broken)
        node = _vendor_node(truncating_vendor_node, _node_entity_id(), "short")
        before = _snapshot()
        result = grift_import(_doc_with_node(node))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert truncating_vendor_node.ENTITY_TYPE in error.message, error.message
        assert node["entity"]["entity_id"] in error.message, error.message
        assert "ValueError" in error.message, error.message
        assert error.path.endswith(".node"), error.path
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"


def _partial_doc(updates: list[dict[str, Any]]) -> str:
    """A document whose batch carries one `updates` section: records that change only what they carry."""
    batch_id = _batch_entity_id()
    container = _batch_container(batch_id)
    container["updates"] = {"on_missing": "error", "on_other_source": "overwrite", "nodes": updates, "edges": []}
    return json.dumps(_minimal_doc(batches=[container]))


class TestPartialUpdateMeasuresTheMergedRow:
    def test_a_partial_update_omitting_a_get_name_input_passes_when_the_stored_row_gives_a_name(
        self, truncating_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The writer loads the stored row and sets only the submitted fields, so get_name() sees the stored
        name. Preflight measuring a fresh instance would find no name and refuse a valid partial write."""

        def needs_the_stored_name(self: Any) -> Any:
            if not self.name:
                raise ValueError("name not set")
            return self.name[: self.DISPLAY_LIMIT]

        monkeypatch.setattr(truncating_vendor_node, "get_name", needs_the_stored_name)
        entity_id = _node_entity_id()
        assert grift_import(_doc_with_node(_vendor_node(truncating_vendor_node, entity_id, "Frodo"))).success
        partial = {
            "entity": {"entity_id": entity_id, "entity_type": truncating_vendor_node.ENTITY_TYPE, "dimensions": {}},
            "node": {"vendor_id": entity_id},
        }
        result = grift_import(_partial_doc([partial]))
        assert result.success, result.errors
        assert Entity.objects.get(pk=entity_id).name == "Frodo"

    def test_a_partial_update_whose_merged_name_is_over_the_limit_is_refused(
        self, truncating_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The stored name is 100 characters and get_name() doubles it. A partial record that replaces the
        name with 200 characters computes 400 on the merged row: over the column, refused before any write."""
        monkeypatch.setattr(truncating_vendor_node, "get_name", lambda self: self.name * 2)
        entity_id = _node_entity_id()
        assert grift_import(_doc_with_node(_vendor_node(truncating_vendor_node, entity_id, "a" * 100))).success
        partial = {
            "entity": {"entity_id": entity_id, "entity_type": truncating_vendor_node.ENTITY_TYPE, "dimensions": {}},
            "node": {"vendor_id": entity_id, "name": "b" * 200},
        }
        before = _snapshot()
        result = grift_import(_partial_doc([partial]))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert "400 characters" in error.message, error.message
        assert _snapshot() == before, "the refusal wrote something"


class TestBootSeedingMeasuresWithoutAnAmbientActor:
    def test_a_node_measured_while_boot_seeds_as_the_bootloader_imports_with_no_ambient_actor(
        self, truncating_vendor_node: type[BaseModel]
    ) -> None:
        """Boot seeding (and the schema-parity upgrade path) imports as the bootloader with no ambient
        caller context. The name measurement must take the import's own actor, or it is refused with
        MissingActor; this test fails on the commit that passed no actor into the measurement."""
        from tap_auth.actors import BOOTLOADER, get_builtin_actor
        from tap_grid.caller_context import get_caller_context, set_caller_context

        prior = get_caller_context()
        set_caller_context(None)  # the pytest run carries an ambient actor; boot seeding does not
        try:
            assert get_caller_context() is None
            entity_id = _node_entity_id()
            result = grift_import(
                _doc_with_node(_vendor_node(truncating_vendor_node, entity_id, "a" * 300)),
                actor=get_builtin_actor(BOOTLOADER),
            )
            assert result.success, result.errors
            assert len(Entity.objects.get(pk=entity_id).name) == LIMIT
        finally:
            set_caller_context(prior)


class TestMalformedRemoveIsRefusedBeforeMeasurement:
    def test_a_remove_path_naming_no_field_on_an_existing_node_is_refused_not_raised(
        self, truncating_vendor_node: type[BaseModel]
    ) -> None:
        """The name measurement applies the record's removals to the stored row. A path naming no field of
        the type must be refused by the remove-path check first (remove_path_refused); measuring before that
        check let the removal step raise, and the exception escaped the import instead of a refusal."""
        entity_id = _node_entity_id()
        assert grift_import(_doc_with_node(_vendor_node(truncating_vendor_node, entity_id, "Frodo"))).success
        partial = {
            "entity": {"entity_id": entity_id, "entity_type": truncating_vendor_node.ENTITY_TYPE, "dimensions": {}},
            "node": {"vendor_id": entity_id},
            "remove": [["no_such_field"]],
        }
        before = _snapshot()
        result = grift_import(_partial_doc([partial]))
        assert not result.success
        assert [error.code for error in result.errors] == ["remove_path_refused"], result.errors
        assert _snapshot() == before, "the refusal wrote something"
        assert Entity.objects.get(pk=entity_id).name == "Frodo"


# ---------------------------------------------------------------------------
# A node whose get_name() formats a date-time (0.10.0 defect, fixed in 0.10.1). The writer converts each
# payload value to its field's type (Django's full_clean turns an ISO string into a datetime) before it reads
# get_name(). Preflight must measure the same converted values: on the raw string, strftime raises and the
# node is refused, which failed github-core, zizmor and fedramp-20x-vdr on their main write path.
# ---------------------------------------------------------------------------


@pytest.fixture
def dated_vendor_node() -> Iterator[type[BaseModel]]:
    saved = _entity_model_registry.all()
    try:

        class DatedVendorNode(BaseModel):
            ENTITY_TYPE: ClassVar[str] = "tap_grid__dated_vendor_node"
            NATURAL_KEY: ClassVar[tuple[str, ...]] = ("vendor_id",)
            FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = {
                "vendor_id": {"type": "string", "minLength": 1},
                "seen_at": {"type": "string"},
            }
            CREATE_REQUIRED: ClassVar[list[str]] = ["vendor_id", "seen_at"]
            vendor_id = models.CharField(max_length=64)
            seen_at = models.DateTimeField(null=True, blank=True)

            class Meta(BaseModel.Meta):
                app_label = "tap_grid"
                db_table = "tap_grid__dated_vendor_node"

            def get_name(self) -> str:
                if self.seen_at is None:
                    return self.vendor_id
                return f"{self.vendor_id} {self.seen_at:%Y-%m-%d}"

        with connection.schema_editor() as editor:
            editor.create_model(DatedVendorNode)
            editor.create_model(DatedVendorNode.history.model)
        yield DatedVendorNode
    finally:
        apps.all_models["tap_grid"].pop("datedvendornode", None)
        apps.all_models["tap_grid"].pop("historicaldatedvendornode", None)
        apps.clear_cache()
        _entity_model_registry._reset_for_testing(saved)


def _dated_node(model: type[BaseModel], entity_id: str, seen_at: str) -> dict[str, Any]:
    return {
        "entity": {"entity_id": entity_id, "entity_type": model.ENTITY_TYPE, "dimensions": {}},
        "node": {"vendor_id": entity_id, "seen_at": seen_at},
    }


class TestTheStoredNameOfADateTimeNode:
    def test_a_new_node_with_an_iso_date_time_imports_and_stores_the_formatted_name(
        self, dated_vendor_node: type[BaseModel]
    ) -> None:
        """Create path. The payload's seen_at is an ISO string; the writer stores get_name() of the converted
        datetime. Preflight must measure that name, not refuse the node."""
        entity_id = _node_entity_id()
        result = grift_import(_doc_with_node(_dated_node(dated_vendor_node, entity_id, "2027-01-01T12:00:00+00:00")))
        assert result.success, result.errors
        assert Entity.objects.get(pk=entity_id).name == f"{entity_id} 2027-01-01"

    def test_a_partial_update_with_an_iso_date_time_measures_the_converted_value(
        self, dated_vendor_node: type[BaseModel]
    ) -> None:
        """Partial path. The stored row is loaded, the record's seen_at is laid over it as a raw string, and the
        merged row's get_name() must see a datetime. The measurement converts it the same way the writer does."""
        entity_id = _node_entity_id()
        assert grift_import(
            _doc_with_node(_dated_node(dated_vendor_node, entity_id, "2027-01-01T12:00:00+00:00"))
        ).success
        partial = {
            "entity": {"entity_id": entity_id, "entity_type": dated_vendor_node.ENTITY_TYPE, "dimensions": {}},
            "node": {"seen_at": "2027-01-02T08:30:00+00:00"},
        }
        result = grift_import(_partial_doc([partial]))
        assert result.success, result.errors
        assert Entity.objects.get(pk=entity_id).name == f"{entity_id} 2027-01-02"


class TestAMeasurementThatCannotFinishIsARefusalNamingTheRightThing:
    def test_a_model_whose_constructor_raises_is_refused_at_preflight_not_raised(
        self, dated_vendor_node: type[BaseModel], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Create path. The measurement builds the instance before it sets any field. A constructor that raises
        must come back as a structured preflight refusal naming the model and the exception, not escape the import."""

        def refuse(self: Any, *args: Any, **kwargs: Any) -> None:
            raise ValueError("no instance for this model")

        monkeypatch.setattr(dated_vendor_node, "__init__", refuse)
        entity_id = _node_entity_id()
        before = _snapshot()
        result = grift_import(_doc_with_node(_dated_node(dated_vendor_node, entity_id, "2027-01-01T12:00:00+00:00")))
        assert not result.success
        assert len(result.errors) == 1, result.errors
        error = result.errors[0]
        assert (error.code, error.phase) == ("schema_validation_failed", "schema"), error
        assert "ValueError" in error.message and entity_id in error.message, error.message
        assert result.imported_batches == [] and result.skipped_batches == []
        assert _snapshot() == before, "the refusal wrote something"

    def test_an_invalid_date_is_refused_by_the_writers_validation_error(self, dated_vendor_node: type[BaseModel]) -> None:
        """Create path. The date does not convert, so the name cannot be read. The refusal must be the writer's own
        validation error (it names the value and the format), and not a masked "could not compute its stored name"."""
        entity_id = _node_entity_id()
        before = _snapshot()
        result = grift_import(_doc_with_node(_dated_node(dated_vendor_node, entity_id, "not-a-date")))
        assert not result.success
        messages = " ".join(error.message for error in result.errors)
        assert "invalid format" in messages, result.errors
        assert "could not compute" not in messages, result.errors
        # The writer's refusal, not preflight's: the batch fails at the node, as in test_grift_boundary's
        # execution_failed cases, with nothing written.
        assert [(e.code, e.phase) for e in result.errors] == [("execution_failed", "execution")], result.errors
        assert result.counts.batches_imported == 0
        assert result.imported_batches[0].nodes_imported == 0 and result.imported_batches[0].errors_count == 1
        assert _snapshot() == before, "the refusal wrote something"
