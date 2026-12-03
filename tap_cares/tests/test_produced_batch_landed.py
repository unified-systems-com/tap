"""A batch the import rolls back is never claimed as imported (req-tap-cares-collector-grift-import-13).

tenable job 28 (2026-12-03): the run's only batch failed while it was written and rolled back. The
report then carried both `GRIFT_BATCH_REJECTED` and a `PRODUCED_BATCH_LINK_FAILED` claiming the same
batch as `imported`, because the importer keeps an executed batch in `imported_batches` for reporting
and the claim read every entry. These run the real importer and a real collector run.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.services import run_collection
from tap_cares.tests.fakes import NotConfigurable, codes, seed_test_configurations
from tap_grid.grift import grift_import
from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _minimal_doc

SCOPE = "tap_cares.tests.fakes"
WEB = {"tap.graph": "web"}


def _panel_doc() -> dict[str, Any]:
    node = {
        "entity": {"entity_id": str(uuid.uuid7()), "entity_type": "panel", "name": "P", "dimensions": WEB},
        "node": {"name": "P", "slug": "p", "description": "", "view": "tap_web/panel_error.html"},
    }
    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=[node])])


def _boom(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("injected batch-level failure")


class SubmitsOneBatchThatRollsBack(NotConfigurable, CollectorBase):
    """Fails only its own batch's write, so the job's own records are written as usual."""

    def run(self, ctx: Any) -> None:
        import tap_grid.services as services

        ctx.report.declare_no_scopes()
        real = getattr(services, "_execute_write_pipeline")
        setattr(services, "_execute_write_pipeline", _boom)
        try:
            ctx.submit_grift(_panel_doc())
        finally:
            setattr(services, "_execute_write_pipeline", real)


@pytest.mark.django_db(transaction=True)
class TestRolledBackBatchIsNotClaimed:
    @pytest.mark.spec("req-tap-cares-collector-grift-import-13")
    def test_the_importer_marks_a_rolled_back_batch_as_not_landed(self, monkeypatch) -> None:
        import tap_grid.services as services

        monkeypatch.setattr(services, "_execute_write_pipeline", _boom)
        result = grift_import(_panel_doc())
        assert result.counts.batches_imported == 0
        assert len(result.imported_batches) == 1 and not result.imported_batches[0].landed

    @pytest.mark.spec("req-tap-cares-collector-grift-import-13")
    def test_a_run_whose_batch_rolled_back_records_one_error_and_no_link_failure(self) -> None:
        register_collector(
            key="rolled_back", cls=SubmitsOneBatchThatRollsBack, scope=SCOPE, name="Rolled back", description="landed fixture"
        )
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:rolled_back"))
        job = run_collection(collector)
        job.refresh_from_db()
        errors = codes(job, "error")
        assert "GRIFT_BATCH_REJECTED" in errors
        assert "PRODUCED_BATCH_LINK_FAILED" not in errors
        assert job.status == "failed"
