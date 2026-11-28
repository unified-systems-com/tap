"""Which configuration a run uses, the revision it pins at start, and the code that ran.

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-selection-2,
-delivery-1/-2/-4, -traceability-1) and tap_cares/specs/spec-tap-cares-collector.md
(req-tap-cares-collector-version-2, -3, -4).
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, CollectionJobStatus, Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_record import RunConfigurationSelectionError, source_hash
from tap_cares.services import create_run_configuration, run_collection, update_run_configuration
from tap_cares.tests.fakes import NotConfigurable, seed_test_configurations

SCOPE = "tap_cares.tests.runrecord"
SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/run-record/v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["regions"],
    "properties": {"regions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
}
SEEN: list[Any] = []


class Regional(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True
    COLLECTOR_VERSION: ClassVar[int] = 4

    def run(self) -> None:
        SEEN.append(self.config)


class Fixed(NotConfigurable, CollectorBase):
    def run(self) -> None:
        SEEN.append(self.config)


class InheritsAVersion(Regional):
    """Declares no COLLECTOR_VERSION of its own: rule 1 does not count the parent's."""


@pytest.fixture
def collectors(isolate_collector_registry) -> dict[str, Collector]:
    SEEN.clear()
    for key, cls in (("regional", Regional), ("fixed", Fixed), ("child", InheritsAVersion)):
        register_collector(key=key, cls=cls, scope=SCOPE, name=f"rr {key}", description="run-record test")
    reconcile_collector_nodes()
    seed_test_configurations()
    rows = cast("list[Collector]", list(Collector.objects.filter(collector_registry__startswith=SCOPE)))
    return {c.collector_registry.split(":")[1]: c for c in rows}


def _config(key: str, regions: list[str]) -> RunConfiguration:
    return create_run_configuration(component=f"{SCOPE}:{key}", name="/".join(regions), settings={"regions": regions})


@pytest.mark.django_db(transaction=True)
class TestSelection:
    """req-tap-cares-runconfig-selection-2."""

    def test_one_configuration_is_used(self, collectors):
        job = run_collection(collectors["fixed"])
        assert job.status == CollectionJobStatus.SUCCESSFUL, job.summary
        assert job.run_configuration_id is not None

    def test_no_configuration_refused_before_any_write(self, collectors):
        before = CollectionJob.objects.count()
        with pytest.raises(RunConfigurationSelectionError, match="no run configuration"):
            run_collection(collectors["regional"])
        assert CollectionJob.objects.count() == before

    def test_two_configurations_need_a_choice(self, collectors):
        a, b = _config("regional", ["a"]), _config("regional", ["b"])
        with pytest.raises(RunConfigurationSelectionError, match="name the one to run"):
            run_collection(collectors["regional"])
        job = run_collection(collectors["regional"], run_configuration=b)
        assert job.run_configuration_id == b.entity_id
        assert job.status == CollectionJobStatus.SUCCESSFUL, job.summary
        assert a.entity_id != b.entity_id

    def test_another_components_configuration_refused(self, collectors):
        mine = _config("regional", ["a"])
        with pytest.raises(RunConfigurationSelectionError, match="does not configure"):
            run_collection(collectors["fixed"], run_configuration=mine)


@pytest.mark.django_db(transaction=True)
class TestPinAndDelivery:
    """-delivery-1/-2/-4 and -traceability-1."""

    def test_the_collector_receives_the_pinned_revision(self, collectors):
        cfg = _config("regional", ["us-east-1"])
        update_run_configuration(cfg.entity_id, settings={"regions": ["eu-west-1"]})  # the revision to run
        job = run_collection(collectors["regional"])
        assert job.status == CollectionJobStatus.SUCCESSFUL, job.summary
        [received] = SEEN
        assert received.settings == {"regions": ["eu-west-1"]}
        assert (received.run_configuration_entity_id, received.run_configuration_version) == (cfg.entity_id, 2)
        assert (job.run_configuration_history_id, job.run_configuration_version) == (
            received.run_configuration_history_id,
            2,
        )
        # The pin retrieves exactly what the collector received (-traceability-1, -delivery-5).
        row = RunConfiguration.history.model.objects.get(history_id=job.run_configuration_history_id)
        assert (row.entity_id, row.settings, row.secret_ref) == (cfg.entity_id, received.settings, received.secret_ref)

    def test_not_configurable_runs_with_empty_settings(self, collectors):
        job = run_collection(collectors["fixed"])
        [received] = SEEN
        assert received.settings == {} and received.run_configuration_entity_id == job.run_configuration_id
        assert job.run_configuration_history_id is not None

    def test_a_retired_configuration_fails_the_run_at_start(self, collectors):
        from tap_cares.services import delete_run_configuration

        cfg = _config("regional", ["a"])
        job = run_collection(collectors["regional"])
        delete_run_configuration(cfg.entity_id)
        assert job.status == CollectionJobStatus.SUCCESSFUL
        with pytest.raises(RunConfigurationSelectionError):
            run_collection(collectors["regional"], run_configuration=cfg)


@pytest.mark.django_db(transaction=True)
class TestCodeIdentity:
    """req-tap-cares-collector-version-2, -3, -4."""

    def test_the_run_records_the_loaded_code(self, collectors):
        _config("regional", ["a"])
        job = run_collection(collectors["regional"])
        assert job.collector_version == 4
        assert job.plugin_slug == SCOPE
        assert job.source_hash == source_hash(Regional) and len(job.source_hash) == 64

    def test_an_inherited_version_is_not_recorded(self, collectors):
        _config("child", ["a"])
        job = run_collection(collectors["child"])
        assert job.status == CollectionJobStatus.SUCCESSFUL, job.summary
        assert job.collector_version is None

    def test_an_unreadable_source_leaves_the_hash_empty(self):
        Ghost = type("Ghost", (), {"__module__": "no.such.module"})
        assert source_hash(Ghost) == ""

    def test_the_idempotency_key_is_unique_per_configuration(self, collectors):
        """-concurrency-8's column: a second job with the same key in one configuration is refused."""
        from tap_grid.services import _create_node_internal

        cfg_id = str(uuid.uuid7())
        first = _create_node_internal(
            "collection_job", {"name": "j1", "run_configuration_id": cfg_id, "idempotency_key": "k"}
        )
        second = _create_node_internal(
            "collection_job", {"name": "j2", "run_configuration_id": cfg_id, "idempotency_key": "k"}
        )
        other = _create_node_internal(
            "collection_job", {"name": "j3", "run_configuration_id": str(uuid.uuid7()), "idempotency_key": "k"}
        )
        assert first.success and other.success
        assert not second.success
