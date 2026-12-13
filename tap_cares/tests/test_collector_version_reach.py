"""A collector's authored version is recorded on its run and reached from a row (req-tap-cares-collector-version).

A real collector run with a declared COLLECTOR_VERSION writes one panel row. From that row, the
batch that last changed it carries the authored version in ``metadata.collector``, and that batch
is linked to the run by an inbound PRODUCED_BATCH edge, so the version is reachable from the row.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.services import run_collection
from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations
from tap_cares.tests.test_produced_batch_landed import _panel_doc
from tap_grid.models import Batch, Edge, Entity

SCOPE = "tap_cares.tests.fakes"


class VersionedCollector(NotConfigurable, CollectorBase):
    """Declares its authored version in its own body and writes one panel row."""

    COLLECTOR_VERSION = 4

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.submit_grift(_panel_doc())


@pytest.mark.django_db(transaction=True)
class TestAuthoredVersionOnTheRun:
    @pytest.mark.spec("req-tap-cares-collector-version-2")
    @pytest.mark.spec("req-tap-cares-collector-version-6")
    def test_the_run_records_the_version_and_the_batch_names_it(self) -> None:
        register_collector(
            key="versioned", cls=VersionedCollector, scope=SCOPE, name="Versioned", description="version fixture"
        )
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:versioned"))
        job = run_collection(collector)
        job.refresh_from_db()
        assert job.collector_version == 4

        # Rule 2: the run records the plugin's slug and release, and the distribution's commit when it records one.
        # This fixture's plugin is not an installed distribution, so the release and commit are empty.
        assert job.plugin_slug == SCOPE
        assert job.plugin_release == ""
        assert job.plugin_commit == ""

        batch_id = Entity.objects.get(entity_type="panel").last_changed_batch_id
        batch = Batch.objects.get(entity_id=batch_id)
        # Rule 6: the batch names the collector's key, authored version, plugin slug and release.
        stamp = batch.metadata["collector"]
        assert stamp["collector_version"] == 4
        assert stamp["registry_key"] == f"{SCOPE}:versioned"
        assert stamp["entity_id"] and stamp["plugin_slug"] == SCOPE and "plugin_release" in stamp

    @pytest.mark.spec("req-tap-cares-collector-version-8")
    def test_a_row_reaches_the_authored_version_through_its_batch_and_the_run(self) -> None:
        register_collector(
            key="versioned_reach", cls=VersionedCollector, scope=SCOPE, name="Versioned", description="version fixture"
        )
        reconcile_collector_nodes()
        seed_test_configurations()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:versioned_reach"))
        job = run_collection(collector)
        job.refresh_from_db()

        row = Entity.objects.get(entity_type="panel")
        batch = Batch.objects.get(entity_id=row.last_changed_batch_id)
        link = Edge.objects.get(edge_type="PRODUCED_BATCH", to_entity_id=batch.entity_id)
        run_version = link.from_entity.collectionjob.collector_version
        assert link.from_entity_id == job.entity_id  # the edge's source is this run, not another job
        assert link.properties["disposition"] == "imported"  # the claim the run made, and the edge records it
        assert run_version == 4
        assert batch.metadata["collector"]["collector_version"] == run_version
