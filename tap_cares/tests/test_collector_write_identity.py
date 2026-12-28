"""A batch a collector's code opens during its run is recorded as the collector's (``req-grift-yield`` rule 1).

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
from tap_grid.caller_context import CallerContext
from tap_grid.models import Batch
from tap_grid.services import create_node
from tap_grid.tests.test_grift import _batch_container, _minimal_doc

SCOPE = "tap_cares.tests.fakes"
WEB = {"tap.graph": "web"}
SUBMITTED: list[str] = []
DIRECT: list[str] = []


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
        # A service call of the collector's own, outside `submit_grift`, in a batch it names.
        direct = CallerContext(batch_id=str(uuid.uuid7()), batch_name="collector direct write")
        DIRECT.append(str(direct.batch_id))
        made = create_node(
            "panel",
            {"name": "D", "slug": "identity-d", "description": "", "view": "tap_web/panel_error.html"},
            caller_context=direct,
        )
        assert made.success, made.errors


@pytest.mark.django_db(transaction=True)
class TestACollectorRunsBatchIsTheCollectors:
    @pytest.mark.spec("req-grift-yield-13")
    def test_the_imported_batch_names_the_plugin_and_the_collector(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from tap_grid.tests.join_spy import assert_joins_kept_identity, record_joins

        joins = record_joins(monkeypatch)
        SUBMITTED.clear()
        DIRECT.clear()
        register_collector(key="identity", cls=SubmitsOneBatch, scope=SCOPE, name="Identity", description="fixture")
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:identity"))
        job = run_collection(collector)
        job.refresh_from_db()
        assert job.status == "complete", job.status
        imported = cast("Batch", Batch.all_objects.get(entity_id=SUBMITTED[0]))
        # The identity names the configuration the run executed (req-grift-yield rule 1, owner
        # ruling 2026-12-28): the one core pinned on the job.
        assert job.run_configuration_id is not None
        assert imported.write_identity == {
            "kind": "collector",
            "plugin": SCOPE,
            "component": "identity",
            "configuration": str(job.run_configuration_id),
        }
        # Rule 1: a batch the collector's code opens by a service call of its own is the collector's
        # too, not the shared collector program actor's.
        direct = cast("Batch", Batch.all_objects.get(entity_id=DIRECT[0]))
        assert direct.write_identity == imported.write_identity
        # The run's own bookkeeping batch is core's write, made as the collector program actor.
        assert produced_batches(job.entity_id)
        lifecycle = Batch.all_objects.filter(source__startswith="tap_cares").exclude(entity_id=SUBMITTED[0])
        actor = str(get_builtin_actor(COLLECTOR).pk)
        assert lifecycle.exists()
        assert all(cast("Batch", b).write_identity == {"kind": "user", "user": actor} for b in lifecycle)
        # The run's record (its declared scopes, its row count) is written into the lifecycle batch as
        # the actor that opened it, though the collector's own code triggered both from inside the run's
        # write scope: a run's record is written under its lifecycle batch's identity.
        assert_joins_kept_identity(joins, str(job.entity.last_changed_batch_id))
