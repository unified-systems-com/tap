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
from tap_cares.models import CollectionJob, Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_record import RunConfigurationSelectionError, source_hash
from tap_cares.runs import RunStatus
from tap_cares.services import create_run_configuration, run_collection, update_run_configuration
from tap_cares.tests.fakes import RECONCILE_OFF, NotConfigurable, report_summary, seed_test_configurations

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
    SECRET_KINDS: ClassVar[dict[str, Any]] = {"test_token": {"type": "object", "required": ["token"]}}

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        SEEN.append(self.config)


class Fixed(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        SEEN.append(self.config)


class NoKinds(CollectorBase):
    """Configurable, and names no envelope kind."""

    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


class InheritsAVersion(Regional):
    """Declares no COLLECTOR_VERSION of its own: rule 1 does not count the parent's."""


@pytest.fixture
def envelopes() -> Any:
    """Two loaded envelopes of the kind Regional declares, and one of another kind."""
    from pathlib import Path

    from tap_cares.secrets.models import Secret, SecretRef
    from tap_cares.secrets.registry import secret_registry

    saved = secret_registry.all()
    for key, kind, data in (
        ("account_a", "test_token", {"token": "tok-account-a"}),
        ("account_b", "test_token", {"token": "tok-account-b"}),
        ("wrong_kind", "other_kind", {"token": "tok-wrong-kind"}),
        ("bad_data", "test_token", {"nope": 1}),
    ):
        ref = SecretRef(scope=SCOPE, key=key)
        secret_registry.register(key, Secret(ref, kind, "test", data, {}, Path("/dev/null")), scope=SCOPE)
    yield
    secret_registry._reset_for_testing(saved)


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
    return create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:{key}", name="/".join(regions), settings={"regions": regions})


@pytest.mark.django_db(transaction=True)
class TestSelection:
    """req-tap-cares-runconfig-selection-2."""

    def test_one_configuration_is_used(self, collectors):
        job = run_collection(collectors["fixed"])
        assert job.status == RunStatus.COMPLETE, report_summary(job)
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
        assert job.status == RunStatus.COMPLETE, report_summary(job)
        assert a.entity_id != b.entity_id

    def test_another_components_configuration_refused(self, collectors):
        mine = _config("regional", ["a"])
        with pytest.raises(RunConfigurationSelectionError, match="does not configure"):
            run_collection(collectors["fixed"], run_configuration=mine)


@pytest.mark.django_db(transaction=True)
class TestPinAndDelivery:
    """-delivery-1/-2/-4 and -traceability-1."""

    # The pin reads run-configuration history on the default connection as the collector actor.
    def test_the_collector_receives_the_pinned_revision(self, collectors):
        cfg = _config("regional", ["us-east-1"])
        update_run_configuration(cfg.entity_id, settings={"regions": ["eu-west-1"]})  # the revision to run
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.COMPLETE, report_summary(job)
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
        assert job.status == RunStatus.COMPLETE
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
        assert job.status == RunStatus.COMPLETE, report_summary(job)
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


class NoOverlap(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        SEEN.append(self.config)


class Capped(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = True
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = False

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        SEEN.append(self.config)


def _live_run(config_id: uuid.UUID, run_mode: str = "full", node_type: str = "collection_job") -> uuid.UUID:
    """A run of `config_id` still in flight (under ImmediateBackend real runs finish inline)."""
    from tap_grid.services import _create_node_internal

    result = _create_node_internal(
        node_type,
        {"name": "in flight", "status": "running", "run_configuration_id": str(config_id), "run_mode": run_mode},
    )
    assert result.success, result.errors
    return uuid.UUID(str(result.entity_id))


@pytest.fixture
def admission(collectors) -> dict[str, Collector]:
    for key, cls in (("nooverlap", NoOverlap), ("capped", Capped)):
        register_collector(key=key, cls=cls, scope=SCOPE, name=f"rr {key}", description="admission test")
    reconcile_collector_nodes()
    seed_test_configurations()
    return {
        c.collector_registry.split(":")[1]: c
        for c in cast("list[Collector]", list(Collector.objects.filter(collector_registry__startswith=SCOPE)))
    }


@pytest.mark.django_db(transaction=True)
class TestAdmission:
    """req-tap-cares-runconfig-concurrency-2, -3, -4, -7, -8, -10."""

    def test_within_one_configuration_refused_naming_the_live_run(self, admission):
        from tap_cares.run_record import configurations_of

        [cfg] = configurations_of(admission["nooverlap"])
        blocker = _live_run(cfg.entity_id)
        job = run_collection(admission["nooverlap"])
        assert (job.status, job.refusal_reason, job.blocked_by_job_id) == ("failed", "overlap_refused", blocker)
        assert job.run_configuration_id == cfg.entity_id and job.run_configuration_history_id is None
        assert job.task_result_id == "" and SEEN == []  # nothing enqueued, no component code ran
        assert str(blocker) in report_summary(job)

    def test_a_finished_run_does_not_block(self, admission):
        first = run_collection(admission["nooverlap"])
        second = run_collection(admission["nooverlap"])
        assert (first.status, second.status) == ("complete", "complete")

    def test_across_configurations_refused_when_forbidden(self, admission):
        a = create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:capped", name="a", settings={"regions": ["a"]})
        b = create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:capped", name="b", settings={"regions": ["b"]})
        blocker = _live_run(a.entity_id)
        job = run_collection(admission["capped"], run_configuration=b)
        assert (job.refusal_reason, job.blocked_by_job_id) == ("overlap_refused", blocker)
        assert "another of this collector's configurations" in report_summary(job)

    def test_overlap_within_allowed_until_the_cap(self, admission):
        cfg = create_run_configuration(
            **RECONCILE_OFF,
            component=f"{SCOPE}:capped", name="c", settings={"regions": ["a"]}, max_concurrent_runs=2
        )
        _live_run(cfg.entity_id)
        admitted = run_collection(admission["capped"])
        assert admitted.status == "complete" and admitted.refusal_reason == ""
        _live_run(cfg.entity_id)
        refused = run_collection(admission["capped"])
        assert refused.refusal_reason == "overlap_refused" and "max_concurrent_runs" in report_summary(refused)

    @pytest.mark.spec("req-tap-cares-runconfig-concurrency-13")
    def test_a_self_test_opens_while_a_full_run_holds_the_slot(self, admission):
        from tap_cares.run_record import configurations_of

        [cfg] = configurations_of(admission["nooverlap"])
        _live_run(cfg.entity_id)
        probe = run_collection(admission["nooverlap"], run_mode="self_test_only")
        assert (probe.refusal_reason, probe.blocked_by_job_id) == ("", None)
        assert probe.status == "complete"

    @pytest.mark.spec("req-tap-cares-runconfig-concurrency-13")
    def test_a_live_self_test_does_not_block_a_full_run(self, admission):
        from tap_cares.run_record import configurations_of, occupying_collection_jobs

        [cfg] = configurations_of(admission["nooverlap"])
        probe = _live_run(cfg.entity_id, run_mode="self_test_only")
        assert not occupying_collection_jobs().filter(entity_id=probe).exists()
        job = run_collection(admission["nooverlap"])
        assert (job.status, job.refusal_reason) == ("complete", "")

    def test_the_same_idempotency_key_returns_the_same_run(self, admission):
        first = run_collection(admission["nooverlap"], idempotency_key="click-1")
        again = run_collection(admission["nooverlap"], idempotency_key="click-1")
        assert again.entity_id == first.entity_id
        assert CollectionJob.objects.filter(idempotency_key="click-1").count() == 1

    def test_a_refused_run_seals_its_lifecycle_batch(self, admission):
        from tap_cares.run_record import configurations_of
        from tap_grid.models import Batch, BatchStatus

        [cfg] = configurations_of(admission["nooverlap"])
        _live_run(cfg.entity_id)
        job = run_collection(admission["nooverlap"])
        batch = Batch.objects.get(entity_id=job.entity.last_changed_batch_id)
        assert batch.status == BatchStatus.FAILED and "overlap_refused" in batch.error_message


STAMP_BATCH: dict[str, Any] = {}


def _stamp_document(batch_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    from tap_cares.tests.test_produced_batch_claims import _document

    doc = _document(batch_id)
    if metadata is not None:
        doc["batches"][0]["batch_node"]["metadata"] = metadata
    return doc


class Imports(NotConfigurable, CollectorBase):
    COLLECTOR_VERSION: ClassVar[int] = 2

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.submit_grift(_stamp_document(STAMP_BATCH["id"], STAMP_BATCH.get("metadata")))


@pytest.fixture
def importer(collectors) -> Collector:
    register_collector(key="imports", cls=Imports, scope=SCOPE, name="rr imports", description="stamp test")
    reconcile_collector_nodes()
    seed_test_configurations()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:imports"))


@pytest.mark.django_db(transaction=True)
class TestBatchStamp:
    """req-tap-cares-runconfig-traceability-2; req-tap-cares-collector-version-6, -7, -13."""

    def test_every_imported_batch_names_the_revision_and_the_code(self, importer):
        from tap_grid.models import Batch

        STAMP_BATCH.clear()
        STAMP_BATCH.update(id=str(uuid.uuid7()), metadata={"note": "kept"})
        job = run_collection(importer)
        assert job.status == RunStatus.COMPLETE, report_summary(job)
        meta = Batch.objects.get(entity_id=STAMP_BATCH["id"]).metadata
        assert meta["note"] == "kept"
        assert meta["run_configuration"] == {
            "entity_id": str(job.run_configuration_id),
            "history_id": job.run_configuration_history_id,
            "version": job.run_configuration_version,
            "stamp_dimensions": "none",
        }
        assert meta["collector"]["registry_key"] == f"{SCOPE}:imports"
        assert meta["collector"]["collector_version"] == 2 and meta["collector"]["entity_id"] == str(importer.entity_id)

    def test_the_lifecycle_batch_is_stamped_in_place(self, importer):
        from tap_grid.models import Batch
        from tap_grid.reconcile import RUN_CONFIG_KEY

        STAMP_BATCH.clear()
        STAMP_BATCH.update(id=str(uuid.uuid7()))
        job = run_collection(importer)
        lifecycle = Batch.objects.get(entity_id=job.entity.last_changed_batch_id)
        assert lifecycle.metadata["run_configuration"]["history_id"] == job.run_configuration_history_id
        assert lifecycle.metadata["collector"]["collector_version"] == 2
        assert RUN_CONFIG_KEY in lifecycle.metadata  # its other keys survive

    def test_a_document_that_sets_a_reserved_key_is_refused(self, importer):
        from tap_grid.models import Batch

        STAMP_BATCH.clear()
        STAMP_BATCH.update(id=str(uuid.uuid7()), metadata={"collector": {"registry_key": "someone-else"}})
        job = run_collection(importer)
        assert job.status == RunStatus.FAILED
        assert "core writes for every run" in report_summary(job)
        assert not Batch.objects.filter(entity_id=STAMP_BATCH["id"]).exists()


@pytest.mark.django_db(transaction=True)
class TestSeries:
    """req-tap-cares-runconfig-series-1 and -3: the previous run is the configuration's, under one credential."""

    def _previous(self, collector: Collector, job: CollectionJob) -> uuid.UUID | None:
        from tap_cares.tasks import _previous_run

        batch, _ = _previous_run(str(collector.entity_id), str(job.entity_id))
        if batch is None:
            return None
        return cast("uuid.UUID", CollectionJob.objects.get(entity__last_changed_batch_id=batch.entity_id).entity_id)

    def test_each_configuration_is_its_own_series(self, collectors):
        a, b = _config("regional", ["a"]), _config("regional", ["b"])
        a1 = run_collection(collectors["regional"], run_configuration=a)
        b1 = run_collection(collectors["regional"], run_configuration=b)
        a2 = run_collection(collectors["regional"], run_configuration=a)
        assert self._previous(collectors["regional"], a2) == a1.entity_id  # not b1, which finished later
        assert self._previous(collectors["regional"], b1) is None

    def test_a_new_secret_ref_starts_a_new_series(self, collectors, envelopes):
        cfg = _config("regional", ["a"])
        update_run_configuration(cfg.entity_id, secret_ref=f"{SCOPE}:account_a")
        first = run_collection(collectors["regional"])
        update_run_configuration(cfg.entity_id, secret_ref=f"{SCOPE}:account_b")
        second = run_collection(collectors["regional"])
        assert second.status == RunStatus.COMPLETE, report_summary(second)
        assert self._previous(collectors["regional"], second) is None
        third = run_collection(collectors["regional"])
        assert self._previous(collectors["regional"], third) == second.entity_id
        assert first.entity_id != second.entity_id


class RegionalImports(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.submit_grift(_stamp_document(STAMP_BATCH["id"]))


@pytest.mark.django_db(transaction=True)
class TestObservedByOtherConfigurations:
    """req-tap-cares-runconfig-series-5: what another configuration's successful run last observed."""

    def test_the_other_configurations_observation_is_named(self, collectors):
        from tap_cares.run_record import observed_by_other_configurations

        register_collector(key="regimports", cls=RegionalImports, scope=SCOPE, name="rr ri", description="series")
        reconcile_collector_nodes()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:regimports"))
        a = create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:regimports", name="a", settings={"regions": ["a"]})
        b = create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:regimports", name="b", settings={"regions": ["b"]})
        STAMP_BATCH.clear()
        STAMP_BATCH.update(id=str(uuid.uuid7()))
        job = run_collection(collector, run_configuration=b)
        assert job.status == RunStatus.COMPLETE, report_summary(job)
        node = uuid.uuid5(uuid.NAMESPACE_URL, f"produced-batch-claims/{STAMP_BATCH['id']}")
        assert observed_by_other_configurations(a.entity_id)([node]) == {node}
        assert observed_by_other_configurations(b.entity_id)([node]) == set()
        assert observed_by_other_configurations(a.entity_id)([uuid.uuid7()]) == set()


SCHEMA_V2: dict[str, Any] = {
    "$id": "https://example.test/run-record/v2",
    "type": "object",
    "additionalProperties": False,
    "required": ["zones"],
    "properties": {"zones": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
}


def _regions_to_zones(settings: dict[str, Any]) -> dict[str, Any]:
    return {"zones": settings["regions"]}


@pytest.mark.django_db(transaction=True)
class TestMigrationAtStart:
    """req-tap-cares-runconfig-schema-migration-1, -2, -4."""

    def _at_v1(self, collectors) -> RunConfiguration:
        return _config("regional", ["us-east-1"])

    def test_an_old_revision_is_migrated_and_the_run_pins_the_new_one(self, collectors, monkeypatch):
        cfg = self._at_v1(collectors)
        monkeypatch.setattr(Regional, "CONFIG_SCHEMA", SCHEMA_V2)
        monkeypatch.setattr(Regional, "CONFIG_SCHEMA_VERSION", 2)
        monkeypatch.setattr(Regional, "CONFIG_MIGRATIONS", {2: _regions_to_zones}, raising=False)
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.COMPLETE, report_summary(job)
        stored = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        assert (stored.settings, stored.schema_version, stored.schema_id) == (
            {"zones": ["us-east-1"]},
            2,
            SCHEMA_V2["$id"],
        )
        [received] = SEEN
        assert received.settings == {"zones": ["us-east-1"]} and job.run_configuration_version == 2
        row = RunConfiguration.history.model.objects.get(history_id=job.run_configuration_history_id)
        assert row.settings == received.settings
        from tap_grid.history_invariant import history_drift

        assert history_drift(RunConfiguration, [cfg.entity_id]) == []

    def test_an_unmigratable_revision_fails_the_run_and_is_unchanged(self, collectors, monkeypatch):
        cfg = self._at_v1(collectors)
        monkeypatch.setattr(Regional, "CONFIG_SCHEMA", SCHEMA_V2)
        monkeypatch.setattr(Regional, "CONFIG_SCHEMA_VERSION", 2)
        monkeypatch.setattr(Regional, "CONFIG_MIGRATIONS", {2: lambda s: {"zones": []}}, raising=False)
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.FAILED and "misconfigured" in report_summary(job)
        assert SEEN == []
        assert RunConfiguration.objects.get(entity_id=cfg.entity_id).settings == {"regions": ["us-east-1"]}

    def test_newer_than_the_code_is_refused_and_not_rewritten(self, collectors):
        cfg = self._at_v1(collectors)
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(schema_version=9)  # type: ignore[misc]
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.FAILED and "newer than" in report_summary(job)
        assert RunConfiguration.objects.get(entity_id=cfg.entity_id).schema_version == 9

    def test_a_migration_from_a_stale_revision_cannot_overwrite_an_edit(self, collectors):
        """-schema-migration-5: the write carries the version it migrated from."""
        from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
        from tap_cares.run_configuration import check_declaration
        from tap_cares.run_record import RunConfigurationRefusedAtStart, _migrate_at_start

        cfg = self._at_v1(collectors)
        stale = RunConfiguration.objects.get(entity_id=cfg.entity_id)
        stale_version = stale.entity.version
        update_run_configuration(cfg.entity_id, settings={"regions": ["edited"]})  # lands first
        with (
            acting_as(get_builtin_actor(COLLECTOR)),
            pytest.raises(RunConfigurationRefusedAtStart, match="not written"),
        ):
            _migrate_at_start(stale, check_declaration(Regional), {"regions": ["us-east-1"]}, 1, stale_version)
        assert RunConfiguration.objects.get(entity_id=cfg.entity_id).settings == {"regions": ["edited"]}


SEEN_SELF_TEST: list[Any] = []


class ChecksItsSettings(Regional):
    """Its readiness hook sees the run's configuration (req-tap-cares-runconfig-self-test-1)."""

    @classmethod
    def self_test(cls, config: Any) -> Any:
        SEEN_SELF_TEST.append(config)
        return super().self_test(config)


@pytest.mark.django_db(transaction=True)
class TestReadinessTakesTheConfiguration:
    def test_the_hook_receives_the_runs_config(self, collectors):
        register_collector(key="checks", cls=ChecksItsSettings, scope=SCOPE, name="rr checks", description="hook")
        reconcile_collector_nodes()
        create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:checks", name="c", settings={"regions": ["ap-south-1"]})
        SEEN_SELF_TEST.clear()
        job = run_collection(cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:checks")))
        assert job.status == RunStatus.COMPLETE, report_summary(job)
        [hooked] = SEEN_SELF_TEST
        assert hooked == SEEN[-1] and hooked.settings == {"regions": ["ap-south-1"]}

    @pytest.mark.spec("req-tap-cares-runconfig-self-test-2")
    @pytest.mark.spec("req-tap-cares-run-report-10")
    def test_a_bad_configuration_ends_misconfigured_without_calling_the_hook(self, collectors):
        register_collector(key="checks2", cls=ChecksItsSettings, scope=SCOPE, name="rr checks2", description="hook")
        reconcile_collector_nodes()
        cfg = create_run_configuration(**RECONCILE_OFF, component=f"{SCOPE}:checks2", name="c", settings={"regions": ["a"]})
        RunConfiguration.objects.filter(entity_id=cfg.entity_id).update(settings={"regions": []})  # type: ignore[misc]
        SEEN_SELF_TEST.clear()
        job = run_collection(cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:checks2")))
        assert job.status == RunStatus.FAILED and report_summary(job).startswith("misconfigured")
        assert job.self_test["checks"][0]["code"] == "RUN_CONFIGURATION_INVALID"
        assert SEEN_SELF_TEST == []
        # A core-only ending (req-tap-cares-run-report-10): misconfigured, never scopes_undeclared.
        assert (job.conclusion, job.conclusion_reason) == ("failed", "misconfigured")
        assert job.report["scopes_declared"] == "core"
        assert [e["message_code"] for e in job.report["diagnostics"]["error"]["entries"]] == [
            "RUN_CONFIGURATION_INVALID"
        ]


@pytest.mark.django_db(transaction=True)
class TestCredential:
    """req-tap-cares-runconfig-credential-1, -2."""

    def test_a_loaded_envelope_of_an_undeclared_kind_is_refused_at_save(self, collectors, envelopes):
        from tap_cares.services.run_configuration import RunConfigurationRefused

        with pytest.raises(RunConfigurationRefused, match="other_kind"):
            create_run_configuration(
                **RECONCILE_OFF,
                component=f"{SCOPE}:regional", name="x", settings={"regions": ["a"]}, secret_ref=f"{SCOPE}:wrong_kind"
            )

    def test_a_component_with_no_kinds_takes_no_secret_ref(self, collectors, envelopes):
        from tap_cares.services.run_configuration import RunConfigurationRefused

        register_collector(key="nokinds", cls=NoKinds, scope=SCOPE, name="rr nokinds", description="no kinds")
        reconcile_collector_nodes()
        with pytest.raises(RunConfigurationRefused, match="declares no SECRET_KINDS"):
            create_run_configuration(
                **RECONCILE_OFF,
                component=f"{SCOPE}:nokinds", name="x", settings={"regions": ["a"]}, secret_ref=f"{SCOPE}:account_a"
            )

    def test_an_envelope_not_loaded_saves_and_is_refused_at_run_start(self, collectors, envelopes):
        cfg = _config("regional", ["a"])
        update_run_configuration(cfg.entity_id, secret_ref=f"{SCOPE}:not_provisioned")
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.FAILED and "not loaded" in report_summary(job)
        assert job.self_test["checks"][0]["code"] == "RUN_CONFIGURATION_INVALID" and SEEN == []

    def test_an_envelope_failing_its_kinds_schema_is_refused_at_run_start(self, collectors, envelopes):
        cfg = _config("regional", ["a"])
        update_run_configuration(cfg.entity_id, secret_ref=f"{SCOPE}:bad_data")
        job = run_collection(collectors["regional"])
        assert job.status == RunStatus.FAILED and "schema" in report_summary(job)

    def test_two_configurations_run_with_their_own_envelopes(self, collectors, envelopes):
        """-credential-3."""
        a = create_run_configuration(
            **RECONCILE_OFF,
            component=f"{SCOPE}:regional", name="a", settings={"regions": ["a"]}, secret_ref=f"{SCOPE}:account_a"
        )
        b = create_run_configuration(
            **RECONCILE_OFF,
            component=f"{SCOPE}:regional", name="b", settings={"regions": ["b"]}, secret_ref=f"{SCOPE}:account_b"
        )
        run_collection(collectors["regional"], run_configuration=a)
        run_collection(collectors["regional"], run_configuration=b)
        assert [c.secret_ref for c in SEEN] == [f"{SCOPE}:account_a", f"{SCOPE}:account_b"]


ACCOUNT: dict[str, str] = {}


class SwallowsInstanceRefusal(Regional):
    """A collector that caught confirm_instance's refusal and returned (the latch is what confirm_instance
    sets before raising), having declared it saw everything."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx._instance_refusal = "misconfigured: instance_id_mismatch: test instance reports another id"


@pytest.mark.spec("req-tap-cares-secrets-instance-4")
@pytest.mark.django_db(transaction=True)
def test_a_caught_instance_refusal_still_ends_the_run_misconfigured(collectors, envelopes):
    """#1862 review round 2: catching the refusal must not reach the success close or reconcile."""
    register_collector(key="swallows", cls=SwallowsInstanceRefusal, scope=SCOPE, name="rr swallows", description="ii")
    reconcile_collector_nodes()
    collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:swallows"))
    create_run_configuration(
        **RECONCILE_OFF,
        component=f"{SCOPE}:swallows", name="s", settings={"regions": ["a"]}, secret_ref=f"{SCOPE}:account_a"
    )
    job = run_collection(collector)
    assert job.status == RunStatus.FAILED and "instance_id_mismatch" in report_summary(job)


class VerifiesAccount(Regional):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.confirm_account(ACCOUNT["reached"])
        SEEN.append(self.config)


@pytest.mark.django_db(transaction=True)
class TestAccountIdentity:
    """req-tap-cares-runconfig-credential-5, -6."""

    def test_the_same_account_runs_and_another_is_misconfigured(self, collectors, envelopes):
        from tap_grid.models import Batch

        register_collector(key="verifies", cls=VerifiesAccount, scope=SCOPE, name="rr verifies", description="acct")
        reconcile_collector_nodes()
        collector = cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:verifies"))
        create_run_configuration(
            **RECONCILE_OFF,
            component=f"{SCOPE}:verifies", name="v", settings={"regions": ["a"]}, secret_ref=f"{SCOPE}:account_a"
        )
        ACCOUNT["reached"] = "123456789012"
        first = run_collection(collector)
        assert first.status == RunStatus.COMPLETE, report_summary(first)
        lifecycle = Batch.objects.get(entity_id=first.entity.last_changed_batch_id)
        assert lifecycle.metadata["run_configuration"]["account_identity"] == "123456789012"
        assert run_collection(collector).status == RunStatus.COMPLETE  # rotated, same account
        ACCOUNT["reached"] = "999999999999"
        moved = run_collection(collector)
        assert moved.status == RunStatus.FAILED and "misconfigured" in report_summary(moved)
        assert "123456789012" in report_summary(moved)
