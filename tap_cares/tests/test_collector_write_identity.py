"""A batch a collector run imports is recorded as the collector's (``req-grift-yield`` rule 1).

Runs a real collector run and the real importer.
"""

from __future__ import annotations

import uuid
from typing import Any, cast

import pytest

from tap_auth.actors import COLLECTOR, get_builtin_actor
from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.services import run_collection
from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations
from tap_grid.batch import produced_batches
from tap_grid.models import Batch
from tap_grid.tests.test_grift import _batch_container, _minimal_doc

SCOPE = "tap_cares.tests.fakes"
WEB = {"tap.graph": "web"}
SUBMITTED: list[str] = []


class SubmitsOneBatch(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        batch_id = str(uuid.uuid4())
        SUBMITTED.append(batch_id)
        node = {
            "entity": {"entity_id": str(uuid.uuid7()), "entity_type": "panel", "name": "P", "dimensions": WEB},
            "node": {"name": "P", "slug": "identity-p", "description": "", "view": "tap_web/panel_error.html"},
        }
        ctx.submit_grift(_minimal_doc([_batch_container(batch_id, nodes=[node])]))


@pytest.mark.django_db(transaction=True)
class TestACollectorRunsBatchIsTheCollectors:
    @pytest.mark.spec("req-grift-yield-13")
    def test_the_imported_batch_names_the_plugin_and_the_collector(self) -> None:
        SUBMITTED.clear()
        register_collector(key="identity", cls=SubmitsOneBatch, scope=SCOPE, name="Identity", description="fixture")
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:identity"))
        job = run_collection(collector)
        job.refresh_from_db()
        assert job.status == "complete", job.status
        imported = cast("Batch", Batch.all_objects.get(entity_id=SUBMITTED[0]))
        assert imported.write_identity == {"kind": "collector", "plugin": SCOPE, "collector": "identity"}
        # The run's own bookkeeping batch is core's write, made as the collector program actor.
        assert produced_batches(job.entity_id)
        lifecycle = Batch.all_objects.filter(source__startswith="tap_cares").exclude(entity_id=SUBMITTED[0])
        actor = str(get_builtin_actor(COLLECTOR).pk)
        assert lifecycle.exists()
        assert all(cast("Batch", b).write_identity == {"kind": "user", "user": actor} for b in lifecycle)
