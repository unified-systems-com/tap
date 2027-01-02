"""Stamp dimensions on the run configuration (Issue# 907 - tap).

Spec: tap_cares/specs/spec-tap-cares-run-configuration.md (req-tap-cares-runconfig-stamp-dimensions).

A configuration's `stamp_dimensions` is optional; a member that is not a stamp is refused on the
field on every write path. A collector run carries the pinned revision's stamp on its write scope,
so the importer sets it on what the run writes, each batch records it, and what it replaced reaches
the run's report.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, cast

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector, RunConfiguration
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.runs import RunStatus
from tap_cares.services import create_run_configuration, run_collection, update_run_configuration
from tap_cares.services.run_configuration import RunConfigurationRefused
from tap_cares.stamp_dimensions import (
    dropped_since_previous_revision,
    resolved_stamp,
    sibling_stamp_conflicts,
    stamp_problems,
)
from tap_cares.tests.fakes import RECONCILE_OFF, codes, diagnostics, report_summary
from tap_grid.dimension_names import declared
from tap_grid.models import Batch, Entity
from tap_grid.service_types import WriteOperation
from tap_grid.services import write_batch

SCOPE = "tap_cares.tests.stamp"
SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/stamp/v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["regions"],
    "properties": {"regions": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
}
_REGION = "cfgstamp.region"
_OWNER = "cfgstamp.owner"
_TIER = "cfgstamp.tier"
NODE = str(uuid.uuid5(uuid.NAMESPACE_URL, "tap_cares.tests.stamp/node"))
#: What the collector's next run sends: the batch id and the node's own dimensions.
SENDS: dict[str, Any] = {}


def _document() -> dict[str, Any]:
    from tap_grid.tests.test_grift import _batch_container, _minimal_doc

    node = {
        "entity": {
            "entity_id": NODE,
            "entity_type": "grid_fixtures__node",
            "name": "n",
            "dimensions": dict(SENDS.get("dimensions") or {}),
        },
        "node": {"name": "n", "description": ""},
    }
    return _minimal_doc([_batch_container(SENDS["batch"], nodes=[node])])


class Stamped(CollectorBase):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.submit_grift(_document())


def _dimension(name: str, **payload: Any) -> str:
    result = write_batch(
        [
            WriteOperation(
                verb="create_node",
                type_slug="dimension",
                payload={"name": name, "usable_in_keys": False, **payload},
                dimensions={"tap.graph": "web"},
            )
        ]
    )
    assert result.success, result.errors
    return str(declared(name).id)


@pytest.fixture
def dims() -> dict[str, str]:
    return {name: _dimension(name) for name in (_REGION, _OWNER)}


@pytest.fixture
def collector(isolate_collector_registry: Any) -> Collector:
    SENDS.clear()
    register_collector(key="stamped", cls=Stamped, scope=SCOPE, name="stamped", description="stamp test")
    reconcile_collector_nodes()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:stamped"))


def _config(name: str = "cfg", **fields: Any) -> RunConfiguration:
    return create_run_configuration(
        **RECONCILE_OFF, component=f"{SCOPE}:stamped", name=name, settings={"regions": ["a"]}, **fields
    )


def _run(collector: Collector, config: RunConfiguration, **dimensions: str) -> Any:
    SENDS.clear()
    SENDS.update(batch=str(uuid.uuid7()), dimensions=dimensions)
    job = run_collection(collector, run_configuration=config)
    assert job.status == RunStatus.COMPLETE, report_summary(job)
    return job


def _stored() -> dict[str, Any]:
    return cast("dict[str, Any]", Entity.objects.get(pk=uuid.UUID(NODE)).dimensions)


def _recorded() -> Any:
    return Batch.objects.get(entity_id=SENDS["batch"]).metadata["run_configuration"]["stamp_dimensions"]


@pytest.mark.django_db
class TestOptionalAndValidated:
    """req-tap-cares-runconfig-stamp-dimensions-1."""

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_an_omitted_field_is_accepted_and_stamps_nothing(self, collector: Collector) -> None:
        config = _config()
        assert config.stamp_dimensions is None
        assert resolved_stamp(config.stamp_dimensions) == {}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_an_empty_map_is_accepted_and_stamps_nothing(self, collector: Collector) -> None:
        config = _config(stamp_dimensions={})
        assert resolved_stamp(config.stamp_dimensions) == {}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_stamp_is_stored_as_written_and_resolved_by_id(self, collector: Collector, dims: dict[str, str]) -> None:
        config = _config(stamp_dimensions={_REGION: "eu", dims[_OWNER]: "ops"})
        assert config.stamp_dimensions == {_REGION: "eu", dims[_OWNER]: "ops"}
        assert resolved_stamp(config.stamp_dimensions) == {dims[_REGION]: "eu", dims[_OWNER]: "ops"}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    @pytest.mark.parametrize(
        ("stamp", "says"),
        [
            ({"cfgstamp.nothing": "eu"}, "does not resolve"),
            ({"tap.graph": "web"}, "only the grid writes"),
            ({_REGION: ""}, "non-empty string"),
            ({_REGION: 7}, "non-empty string"),
        ],
    )
    def test_a_member_that_is_not_a_stamp_is_refused_on_the_field(
        self, collector: Collector, dims: dict[str, str], stamp: dict[str, Any], says: str
    ) -> None:
        before = RunConfiguration.all_objects.count()
        with pytest.raises(RunConfigurationRefused) as refused:
            _config(stamp_dimensions=stamp)
        errors = dict(refused.value.errors)
        assert says in errors["stamp_dimensions"]
        assert next(iter(stamp)) in errors["stamp_dimensions"], "the member is named"
        assert RunConfiguration.all_objects.count() == before

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_name_and_an_id_with_different_values_are_refused(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        with pytest.raises(RunConfigurationRefused) as refused:
            _config(stamp_dimensions={_REGION: "eu", dims[_REGION]: "us"})
        assert "both name the dimension" in dict(refused.value.errors)["stamp_dimensions"]

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_name_and_an_id_with_one_value_are_one_entry(self, collector: Collector, dims: dict[str, str]) -> None:
        config = _config(stamp_dimensions={_REGION: "eu", dims[_REGION]: "eu"})
        assert resolved_stamp(config.stamp_dimensions) == {dims[_REGION]: "eu"}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_an_edit_that_breaks_the_stamp_is_refused_and_the_old_one_stays(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        config = _config(stamp_dimensions={_REGION: "eu"})
        with pytest.raises(RunConfigurationRefused):
            update_run_configuration(config.entity_id, stamp_dimensions={"tap.graph": "web"})
        config.refresh_from_db()
        assert config.stamp_dimensions == {_REGION: "eu"}

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-8")
    def test_a_value_that_looks_like_a_template_is_kept_as_written(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        config = _config(stamp_dimensions={_REGION: "${account}"})
        _run(collector, config)
        assert _stored()[dims[_REGION]]["v"] == "${account}"

    def test_stamp_problems_is_empty_for_what_stamps_nothing(self) -> None:
        assert stamp_problems(None) == [] and stamp_problems({}) == []
        assert stamp_problems(["x"]) != []


@pytest.mark.django_db
class TestAKindThatWritesNoGrift:
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-9")
    def test_an_emitter_configuration_with_a_stamp_is_refused(self, dims: dict[str, str]) -> None:
        from tap_cares.tests.emitter_kit import SCOPE as EMITTER_SCOPE
        from tap_cares.tests.emitter_kit import emitter_world

        with emitter_world() as world:
            before = RunConfiguration.all_objects.count()
            with pytest.raises(RunConfigurationRefused) as refused:
                create_run_configuration(
                    component=world.key("scripted"),
                    name="e",
                    settings={"script": [{"send": "upload", "answer": "delivered"}]},
                    secret_ref=f"{EMITTER_SCOPE}:main",
                    stamp_dimensions={_REGION: "eu"},
                )
            assert "write no GRIFT" in dict(refused.value.errors)["stamp_dimensions"]
            assert RunConfiguration.all_objects.count() == before

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-9")
    def test_an_emitter_configuration_with_an_empty_stamp_is_written(self) -> None:
        from tap_cares.tests.emitter_kit import SCOPE as EMITTER_SCOPE
        from tap_cares.tests.emitter_kit import emitter_world

        with emitter_world() as world:
            config = create_run_configuration(
                component=world.key("scripted"),
                name="e",
                settings={"script": [{"send": "upload", "answer": "delivered"}]},
                secret_ref=f"{EMITTER_SCOPE}:main",
                stamp_dimensions={},
            )
            assert not config.stamp_dimensions


@pytest.mark.django_db(transaction=True)
class TestACollectorRunIsStamped:
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-2")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-3")
    def test_what_the_run_writes_carries_the_stamp(self, collector: Collector, dims: dict[str, str]) -> None:
        config = _config(stamp_dimensions={_REGION: "eu", _OWNER: "ops"})
        job = _run(collector, config)
        stored = _stored()
        assert stored[dims[_REGION]]["v"] == "eu" and stored[dims[_OWNER]]["v"] == "ops"
        assert codes(job, "warn") == []

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-6")
    def test_each_batch_records_the_applied_stamp(self, collector: Collector, dims: dict[str, str]) -> None:
        config = _config(stamp_dimensions={_REGION: "eu"})
        job = _run(collector, config)
        meta = Batch.objects.get(entity_id=SENDS["batch"]).metadata["run_configuration"]
        assert meta["stamp_dimensions"] == {dims[_REGION]: "eu"}
        assert meta["history_id"] == job.run_configuration_history_id

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-6")
    def test_a_run_that_stamps_nothing_records_none(self, collector: Collector) -> None:
        _run(collector, _config())
        assert _recorded() == "none"

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-4")
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-11")
    def test_the_configuration_wins_and_the_report_says_so(self, collector: Collector, dims: dict[str, str]) -> None:
        config = _config(stamp_dimensions={_REGION: "eu"})
        job = _run(collector, config, **{_REGION: "us"})
        assert _stored()[dims[_REGION]]["v"] == "eu"
        [entry] = [e for e in diagnostics(job, "warn") if e["message_code"] == "STAMP_OVERRODE_COMPONENT"]
        data = entry["message_data"]
        assert (data["key"], data["old"], data["new"], data["count"]) == (_REGION, "us", "eu", 1)
        assert data["batch_entity_id"] == SENDS["batch"]

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-11")
    def test_two_configurations_overwrite_each_other_and_each_run_warns(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        first = _config("first", stamp_dimensions={_REGION: "us"})
        second = _config("second", stamp_dimensions={_REGION: "eu"})
        assert codes(_run(collector, first), "warn") == []
        job = _run(collector, second)
        assert _stored()[dims[_REGION]]["v"] == "eu"
        [entry] = [e for e in diagnostics(job, "warn") if e["message_code"] == "STAMP_OVERWROTE_OTHER_SOURCE"]
        assert entry["message_data"]["other_owner"]["configuration"] == str(first.entity_id)
        assert "STAMP_OVERWROTE_OTHER_SOURCE" in codes(_run(collector, first), "warn")

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-7")
    def test_a_key_dropped_from_the_stamp_comes_off_at_the_next_run(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        config = _config(stamp_dimensions={_REGION: "eu", _OWNER: "ops"})
        _run(collector, config)
        config = update_run_configuration(config.entity_id, stamp_dimensions={_OWNER: "ops"})
        job = _run(collector, config)
        stored = _stored()
        assert dims[_REGION] not in stored and stored[dims[_OWNER]]["v"] == "ops"
        assert _recorded() == {dims[_OWNER]: "ops"}
        assert codes(job, "info") == [] or "STAMP_KEY_KEPT_BY_OWNER" not in codes(job, "info")

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-12")
    def test_a_dropped_key_the_component_still_sends_stays_and_is_reported(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        config = _config(stamp_dimensions={_REGION: "eu"})
        _run(collector, config)
        # Cleared to empty: the last key is dropped, and the component sends it itself.
        config = update_run_configuration(config.entity_id, stamp_dimensions=None)
        job = _run(collector, config, **{_REGION: "us"})
        assert _stored()[dims[_REGION]]["v"] == "us"
        assert _recorded() == "none"
        [entry] = [e for e in diagnostics(job, "info") if e["message_code"] == "STAMP_KEY_KEPT_BY_OWNER"]
        assert (entry["message_data"]["key"], entry["message_data"]["old"]) == (_REGION, "eu")
        assert job.status == RunStatus.COMPLETE

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-12")
    def test_the_dropped_keys_come_from_the_earlier_revisions_batch(
        self, collector: Collector, dims: dict[str, str]
    ) -> None:
        config = _config(stamp_dimensions={_REGION: "eu", _OWNER: "ops"})
        first = _run(collector, config)
        assert dropped_since_previous_revision(config.entity_id, first.run_configuration_history_id, {}) == {}
        config = update_run_configuration(config.entity_id, stamp_dimensions={_OWNER: "ops"})
        second = _run(collector, config)
        later = second.run_configuration_history_id
        assert dropped_since_previous_revision(config.entity_id, later, {dims[_OWNER]: "ops"}) == {dims[_REGION]: "eu"}
        # A run still pinned to the first revision does not read the newer revision's batch.
        earlier = first.run_configuration_history_id
        assert dropped_since_previous_revision(config.entity_id, earlier, {dims[_REGION]: "eu"}) == {}


@pytest.mark.django_db
class TestABoundedDimension:
    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-1")
    def test_a_value_the_dimension_does_not_allow_is_refused(self, collector: Collector) -> None:
        _dimension(_TIER, values=["gold", "silver"])
        with pytest.raises(RunConfigurationRefused) as refused:
            _config(stamp_dimensions={_TIER: "bronze"})
        assert "not an allowed value" in dict(refused.value.errors)["stamp_dimensions"]
        assert _config(stamp_dimensions={_TIER: "gold"}).stamp_dimensions == {_TIER: "gold"}


@pytest.mark.django_db
class TestSiblingConflicts:
    """req-tap-cares-runconfig-stamp-dimensions-13: what the editor warns of after a save."""

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-13")
    def test_a_sibling_with_a_different_value_is_named(self, collector: Collector, dims: dict[str, str]) -> None:
        _config("first", stamp_dimensions={_REGION: "us"})
        second = _config("second", stamp_dimensions={dims[_REGION]: "eu"})
        [conflict] = sibling_stamp_conflicts(second)
        assert _REGION in conflict and "'eu'" in conflict and "'us'" in conflict and "'first'" in conflict

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-13")
    def test_an_equal_value_and_another_key_raise_nothing(self, collector: Collector, dims: dict[str, str]) -> None:
        _config("first", stamp_dimensions={_REGION: "eu"})
        assert sibling_stamp_conflicts(_config("second", stamp_dimensions={_REGION: "eu"})) == []
        assert sibling_stamp_conflicts(_config("third", stamp_dimensions={_OWNER: "ops"})) == []
        assert sibling_stamp_conflicts(_config("fourth")) == []


class TestRollout:
    """req-tap-cares-runconfig-stamp-dimensions-10: schema only, and no stored configuration is changed."""

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-10")
    def test_the_migration_adds_a_nullable_field_and_holds_no_data_step(self) -> None:
        import importlib

        from django.db import migrations

        added = importlib.import_module("tap_cares.migrations.0037_stamp_dimensions_on_the_run_configuration")
        operations = list(added.Migration.operations)
        assert operations and all(isinstance(op, migrations.AddField) for op in operations)
        for op in operations:
            assert op.name == "stamp_dimensions"
            assert op.field.null is True and not op.field.has_default(), "nothing fills the field in"

    @pytest.mark.spec("req-tap-cares-runconfig-stamp-dimensions-10")
    def test_the_version_step_carries_a_configuration_unchanged(self) -> None:
        from tap_cares.model_links import LINKS
        from tap_grid.version_links import Step

        # 8 is the version the stamp field belongs to; 7 is the workflow node's.
        step = LINKS["run_configuration"].links[8]
        assert isinstance(step, Step)
        record = {"name": "n", "settings": {"a": 1}}
        assert step.upgrade(dict(record)) == record, "a record stated below 8 gains no stamp"
        assert RunConfiguration.MODEL_VERSION == 8
