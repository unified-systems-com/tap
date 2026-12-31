"""A GRIFT entity name over its column's limit is refused at preflight, before any write (Q463, Q466).

The name column is 255 characters. An over-length name used to fail the batch in the database, late and
unnamed. Now the document is refused at the schema phase, naming the entity and its path, and nothing is
written. Edge names are not checked here: that is tap#743, deferred.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tap_grid.grift import grift_import
from tap_grid.models import Batch, BatchEvent, Entity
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
