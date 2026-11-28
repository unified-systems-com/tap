"""The registered pre-commit consistency checks (req-grid-service-batch-precommit-consistency-8..10)."""

from __future__ import annotations

from typing import Any

import pytest

from tap_grid import batch_consistency as bc
from tap_grid.caller_context import CallerContext
from tap_grid.models import Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch


@pytest.fixture
def isolated_checks(monkeypatch):
    monkeypatch.setattr(bc, "_CHECKS", {})


def _schedule(name: str) -> WriteOperation:
    return WriteOperation(
        verb="create_node", type_slug="schedule", payload={"name": name, "cron_expression": "0 0 * * *"}
    )


def _write(ops: list[WriteOperation]) -> Any:
    return write_batch(ops, caller_context=CallerContext(), batch_name="bc test", batch_description="batch check test")


@pytest.mark.django_db
def test_failing_check_rolls_back_and_attributes(isolated_checks):
    seen: list[bc.TouchedEntities] = []

    def refuse_named_bad(touched: bc.TouchedEntities) -> list[bc.ConsistencyFailure]:
        seen.append(touched)
        rows = Entity.objects.filter(id__in=touched.node_ids, name="bad").values_list("id", flat=True)
        return [bc.ConsistencyFailure(eid, "test_inconsistent", "bad is refused") for eid in rows]

    bc.register_batch_check("test.refuse_bad", refuse_named_bad)
    result = _write([_schedule("good"), _schedule("bad")])
    assert not result.success
    [error] = result.results[1].errors
    assert (error.code, error.detail) == ("constraint_violation", {"consistency_check": "test_inconsistent"})
    assert result.results[0].errors == []
    assert not Entity.objects.filter(name__in=["good", "bad"]).exists()  # all-or-nothing
    assert seen and len(seen[0].node_ids) == 2


@pytest.mark.django_db
def test_passing_check_commits(isolated_checks):
    bc.register_batch_check("test.pass", lambda touched: [])
    assert _write([_schedule("fine")]).success
    assert Entity.objects.filter(name="fine").exists()


def test_reregistering_a_different_check_under_a_name_refused(isolated_checks):
    bc.register_batch_check("x", lambda t: [])
    with pytest.raises(ValueError):
        bc.register_batch_check("x", lambda t: [])


def test_pending_edges_reads_only_the_batch_in_progress():
    import uuid

    a, b = uuid.uuid4(), uuid.uuid4()
    assert bc.pending_edges(from_id=a, edge_type="E") == []
    with bc.batch_operations_scope([WriteOperation(verb="create_edge", from_target=a, to_target=b, edge_type="E")]):
        assert bc.pending_edges(from_id=a, edge_type="E") == [b]
        assert bc.pending_edges(from_id=a, edge_type="OTHER") == []
    assert bc.pending_edges(from_id=a, edge_type="E") == []
