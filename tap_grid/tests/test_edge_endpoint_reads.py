"""A create_edge reads its two endpoint rows once, in the statement that locks them (Issue# 1590 - tap)."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from tap_grid.caller_context import CallerContext, get_caller_context, set_caller_context
from tap_grid.models import Edge, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import delete_node, write_batch
from tap_grid.tests.support import make_spine_entity

pytestmark = pytest.mark.django_db

LINK = "PG_LINKS__grid_fixtures"


def _fresh_batch() -> None:
    """The test's own actor, with no batch: each write mints its own batch."""
    bound = get_caller_context()
    set_caller_context(CallerContext(user=bound.user if bound else None))


def _nodes(n: int) -> list[Any]:
    _fresh_batch()
    ops = [
        WriteOperation(verb="create_node", type_slug="grid_fixtures__node", payload={"name": f"e{i}", "kind": f"e{i}"})
        for i in range(n)
    ]
    result = write_batch(ops, batch_name="endpoints", batch_description="endpoint read test nodes")
    assert result.success, result.errors
    return [r.entity_id for r in result.results]


def _edge(a: Any, b: Any) -> WriteOperation:
    return WriteOperation(verb="create_edge", edge_type=LINK, from_target=a, to_target=b, payload={})


def _entity_reads(ops: list[WriteOperation]) -> tuple[int, Any]:
    _fresh_batch()
    with transaction.atomic(), CaptureQueriesContext(connection) as captured:
        result = write_batch(ops, batch_name="edges", batch_description="endpoint read test edges")
    reads = sum(
        q["sql"].lstrip().upper().startswith("SELECT") and 'FROM "tap_entity"' in q["sql"]
        for q in captured.captured_queries
    )
    return reads, result


@pytest.mark.spec("req-grid-service-delete-tombstone-8")
class TestTheLockIsTheRead:
    def test_each_edge_reads_its_endpoints_once(self) -> None:
        """Adding an edge to a batch adds one read of the spine, not five."""
        a, b, c, d = _nodes(4)
        one, result_one = _entity_reads([_edge(a, b)])
        three, result_three = _entity_reads([_edge(a, b), _edge(b, c), _edge(c, d)])
        assert result_one.success and result_three.success, (result_one.errors, result_three.errors)
        assert three - one == 2  # two more edges, one locking read each

    def test_a_missing_endpoint_is_still_not_found_from_first(self) -> None:
        (a,) = _nodes(1)
        missing = uuid.uuid7()
        for op, named in ((_edge(missing, a), missing), (_edge(a, missing), missing)):
            _, result = _entity_reads([op])
            assert not result.success
            assert result.results[-1].errors[0].code == "not_found"
            assert str(named) in result.results[-1].errors[0].message

    def test_both_missing_names_from(self) -> None:
        missing_from, missing_to = uuid.uuid7(), uuid.uuid7()
        _, result = _entity_reads([_edge(missing_from, missing_to)])
        assert not result.success
        assert str(missing_from) in result.results[-1].errors[0].message

    def test_the_one_read_is_the_lock(self) -> None:
        """A single edge's only read of the spine is the locking statement, in ascending id order."""
        a, b = _nodes(2)
        _fresh_batch()
        with transaction.atomic(), CaptureQueriesContext(connection) as captured:
            result = write_batch([_edge(b, a)], batch_name="edges", batch_description="one locked read")
        assert result.success, result.errors
        ids = {str(a).replace("-", ""), str(b).replace("-", "")}
        reads = [
            q["sql"]
            for q in captured.captured_queries
            if q["sql"].lstrip().upper().startswith("SELECT")
            and 'FROM "tap_entity"' in q["sql"]
            and any(i in q["sql"].replace("-", "") for i in ids)
        ]
        assert len(reads) == 1, reads  # reads of the endpoint rows, not the batch's own spine row
        assert "FOR NO KEY UPDATE" in reads[0] and 'ORDER BY "tap_entity"."id" ASC' in reads[0]

    def test_an_edge_whose_endpoint_changed_after_the_lock_is_checked_again(self) -> None:
        a = make_spine_entity("grid_fixtures__node")
        edge = Edge(from_entity_id=a.pk, to_entity_id=a.pk, edge_type=LINK)
        edge._endpoints_locked = (a.pk, a.pk)
        assert edge.endpoints_still_locked()
        edge.to_entity_id = uuid.uuid7()
        assert not edge.endpoints_still_locked()
        with pytest.raises(ValueError, match="does not exist on the spine"):
            edge.save()

    def test_a_tombstoned_endpoint_is_still_refused(self) -> None:
        a, b = _nodes(2)
        _fresh_batch()
        assert delete_node(b, reason="operator", batch_name="drop", batch_description="tombstone an endpoint").success
        _, result = _entity_reads([_edge(a, b)])
        assert not result.success
        assert "is tombstoned; an edge cannot be created onto a tombstone" in result.results[-1].errors[0].message

    def test_edge_save_outside_the_pipeline_still_checks_its_endpoints(self) -> None:
        a = make_spine_entity("grid_fixtures__node")
        with pytest.raises(ValueError, match="does not exist on the spine"):
            Edge(from_entity_id=a.pk, to_entity_id=uuid.uuid7(), edge_type=LINK).save()
        assert Entity.objects.filter(pk=a.pk).exists()
